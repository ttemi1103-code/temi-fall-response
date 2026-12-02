import sys
import textwrap
import time
import unittest

from fall_response.asr_voice import VOICE_QUESTIONS, AsrProcess, AsrVoiceClient, extract_details
from fall_response.incident import IncidentManager, Outcome, SimulatedPlanner, build_summary
from fall_response.models import FallEvent
from fall_response.response_layers import MANDARIN, TAIWANESE, VoiceLayer

from .test_incident_and_app import FakeLayer, FakeNotifier, FakeRobot

EVENT = FallEvent(1.0, "2026-11-04T14:32:00", (300.0, 650.0), 3.0, False, 3.5)


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class FakeAsr:
    """每次收音依序取一項 (收音加辨識花的秒數, 辨識出的文字)；文字為空字串代表沒聽到。"""

    def __init__(self, clock, windows=(), error=None):
        self.clock, self.windows, self.error = clock, list(windows), error
        self.requests = []

    def listen(self, seconds):
        if self.error:
            raise self.error
        self.requests.append(seconds)
        return str(len(self.requests))

    def wait_window(self, window, timeout_s):
        cost, text = self.windows.pop(0) if self.windows else (self.requests[-1] + 1.0, "")
        if cost > timeout_s:
            self.clock.now += timeout_s
            return [], False
        self.clock.now += cost
        return ([text] if text else []), True


class FakeSpeaker:
    def __init__(self, clock=None, cost=0.0):
        self.said, self.clock, self.cost = [], clock, cost

    def speak(self, text, language):
        self.said.append((text, language))
        if self.clock:
            self.clock.now += self.cost


class ExtractDetailsTest(unittest.TestCase):
    def test_pain_location_keeps_side(self):
        self.assertEqual(extract_details("我右膝很痛")["pain_location"], "右膝")

    def test_longer_body_part_wins(self):
        self.assertEqual(extract_details("膝蓋好痛")["pain_location"], "膝蓋")

    def test_several_parts_in_spoken_order(self):
        self.assertEqual(extract_details("腰跟左手都很痛")["pain_location"], "腰、左手")

    def test_no_pain(self):
        self.assertIsNone(extract_details("我的腳不痛")["pain_location"])
        self.assertIsNone(extract_details("我跌倒了")["pain_location"])

    def test_standing_up(self):
        self.assertFalse(extract_details("我站不起來")["can_stand_up"])
        self.assertTrue(extract_details("我可以站")["can_stand_up"])
        self.assertIsNone(extract_details("好痛")["can_stand_up"])

    def test_needs_help(self):
        self.assertTrue(extract_details("快來幫我")["needs_help"])
        self.assertFalse(extract_details("不用幫忙，我沒事")["needs_help"])
        self.assertIsNone(extract_details("好痛")["needs_help"])


class AsrVoiceClientTest(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()

    def confirm(self, asr, speaker=None, timeout_s=20.0, language=MANDARIN):
        client = AsrVoiceClient(asr, speaker or FakeSpeaker(), window_s=6.0, clock=self.clock)
        return client.confirm_voice("2026-11-04T14:32:00", "客廳", language, timeout_s)

    def test_asks_question_then_listens(self):
        speaker = FakeSpeaker()
        asr = FakeAsr(self.clock, [(9.0, "我右膝很痛站不起來")])
        result = self.confirm(asr, speaker, language=TAIWANESE)
        self.assertEqual(speaker.said, [(VOICE_QUESTIONS[TAIWANESE], TAIWANESE)])
        self.assertEqual(asr.requests, [6.0])
        self.assertEqual(result, {
            "responded": True,
            "transcript": "我右膝很痛站不起來",
            "pain_location": "右膝",
            "can_stand_up": False,
            "needs_help": None,
            "language": TAIWANESE,
            "response_latency_s": 9.0,
        })

    def test_listens_again_when_nothing_heard(self):
        asr = FakeAsr(self.clock, [(7.0, ""), (7.0, "我沒事")])
        result = self.confirm(asr)
        self.assertEqual(result["transcript"], "我沒事")
        self.assertEqual(asr.requests, [6.0, 6.0])

    def test_no_answer_before_timeout(self):
        asr = FakeAsr(self.clock)
        result = self.confirm(asr, timeout_s=10.0)
        self.assertEqual(result, {"responded": False, "language": MANDARIN})
        self.assertLessEqual(self.clock.now, 10.0)

    def test_last_window_is_shortened_to_fit(self):
        asr = FakeAsr(self.clock, [(7.0, "")])
        self.confirm(asr, timeout_s=10.0)
        self.assertEqual(asr.requests, [6.0, 3.0])

    def test_recognition_too_slow_counts_as_no_answer(self):
        asr = FakeAsr(self.clock, [(25.0, "太晚才辨識完")])
        self.assertFalse(self.confirm(asr, timeout_s=20.0)["responded"])

    def test_speaking_time_counts_toward_timeout(self):
        speaker = FakeSpeaker(self.clock, cost=5.0)
        asr = FakeAsr(self.clock)
        self.confirm(asr, speaker, timeout_s=10.0)
        self.assertEqual(asr.requests[0], 5.0)

    def test_asr_error_propagates(self):
        asr = FakeAsr(self.clock, error=RuntimeError("語音辨識程式沒有在執行"))
        with self.assertRaises(RuntimeError):
            self.confirm(asr)


class IncidentWithAsrTest(unittest.TestCase):
    def run_incident(self, asr):
        clock = FakeClock()
        asr.clock = clock
        voice = VoiceLayer(AsrVoiceClient(asr, FakeSpeaker(), clock=clock))
        notifier = FakeNotifier()
        manager = IncidentManager(SimulatedPlanner(), FakeRobot(), voice, FakeLayer("肢體", responded=True), notifier)
        return manager.handle(EVENT), notifier

    def test_answer_goes_into_summary(self):
        record, notifier = self.run_incident(FakeAsr(None, [(8.0, "我右膝很痛，站不起來")]))
        self.assertEqual(record.outcome, Outcome.SUMMARY_SENT)
        summary = build_summary(record)
        self.assertEqual(summary["回應方式"], "語音")
        self.assertEqual(summary["長者描述"], "我右膝很痛，站不起來")
        self.assertEqual(summary["疼痛部位"], "右膝")
        self.assertEqual(summary["自行起身"], "無法")
        self.assertEqual(notifier.summaries, [summary])

    def test_asr_failure_calls_contact(self):
        record, notifier = self.run_incident(FakeAsr(None, error=RuntimeError("語音辨識程式沒有在執行")))
        self.assertEqual(record.outcome, Outcome.DIRECT_CALL)
        self.assertEqual(len(notifier.calls), 1)
        self.assertIsNone(record.body_status)


# 模擬 test_asr.py --on-demand：收到 LISTEN 才「收音」，回傳的文字帶有收音編號
FAKE_ASR = textwrap.dedent("""
    import sys, time
    print("載入模型中...", flush=True)
    if sys.argv[1] == "crash":
        print("ASR_READY 等待收音指令", flush=True)
        raise SystemExit("麥克風打不開")
    print("ASR_READY 等待收音指令", flush=True)
    for line in sys.stdin:
        _, window, seconds = line.split()
        print(f"ASR_WINDOW:{window}", flush=True)
        print("正在收音...", flush=True)
        time.sleep(float(seconds))
        if window != "2":
            print(f"ASR_RESULT:第{window}次", flush=True)
        print(f"ASR_DONE:{window}", flush=True)
""")


class AsrProcessTest(unittest.TestCase):
    """用假的 ASR 腳本實際啟動子程序，確認指令與輸出的讀取方式。"""

    def start(self, mode="normal"):
        asr = AsrProcess([sys.executable, "-c", FAKE_ASR, mode])
        asr.start()
        self.addCleanup(asr.close)
        self.assertTrue(asr.wait_ready(5))
        return asr

    def test_listen_returns_text(self):
        asr = self.start()
        window = asr.listen(0.2)
        self.assertEqual(asr.wait_window(window, 5), (["第1次"], True))

    def test_window_without_text(self):
        asr = self.start()
        asr.wait_window(asr.listen(0.1), 5)
        self.assertEqual(asr.wait_window(asr.listen(0.1), 5), ([], True))

    def test_ignores_window_that_timed_out(self):
        asr = self.start()
        first = asr.listen(0.5)
        self.assertEqual(asr.wait_window(first, 0.1), ([], False))
        asr.listen(0.1)  # 第 2 次沒有文字
        third = asr.listen(0.1)
        self.assertEqual(asr.wait_window(third, 5), (["第3次"], True))

    def test_raises_when_process_stopped(self):
        asr = self.start("crash")
        with self.assertRaises(RuntimeError):
            asr.wait_window(asr.listen(1), 5)

    def test_close_stops_process(self):
        asr = self.start()
        asr.close()
        self.assertFalse(asr.running)

    def test_missing_python_raises_os_error(self):
        with self.assertRaises(OSError):
            AsrProcess(["/沒有這個/python"]).start()


if __name__ == "__main__":
    unittest.main()
