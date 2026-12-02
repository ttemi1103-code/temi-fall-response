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
    """依序回傳辨識結果；每項是 (經過秒數, 文字)，文字為 None 代表這段時間沒有辨識到內容。"""

    def __init__(self, clock, script=(), error=None):
        self.clock, self.script, self.error = clock, list(script), error
        self.listening = False
        self.waits = []

    def begin(self):
        self.listening = True

    def end(self):
        self.listening = False

    def next_result(self, timeout_s):
        self.waits.append(timeout_s)
        if self.error:
            raise self.error
        if not self.script or self.script[0][0] > timeout_s:
            self.clock.now += timeout_s
            if self.script:
                self.script[0] = (self.script[0][0] - timeout_s, self.script[0][1])
            return None
        delay, text = self.script.pop(0)
        self.clock.now += delay
        return text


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
        client = AsrVoiceClient(asr, speaker or FakeSpeaker(), followup_s=6.0, clock=self.clock)
        return client.confirm_voice("2026-11-04T14:32:00", "客廳", language, timeout_s)

    def test_asks_question_then_collects_answer(self):
        speaker = FakeSpeaker()
        asr = FakeAsr(self.clock, [(4.0, "我右膝很痛"), (5.0, "站不起來")])
        result = self.confirm(asr, speaker, language=TAIWANESE)
        self.assertEqual(speaker.said, [(VOICE_QUESTIONS[TAIWANESE], TAIWANESE)])
        self.assertEqual(result, {
            "responded": True,
            "transcript": "我右膝很痛站不起來",
            "pain_location": "右膝",
            "can_stand_up": False,
            "needs_help": None,
            "language": TAIWANESE,
            "response_latency_s": 4.0,
        })
        self.assertFalse(asr.listening)

    def test_no_answer_before_timeout(self):
        result = self.confirm(FakeAsr(self.clock), timeout_s=10.0)
        self.assertEqual(result, {"responded": False, "language": MANDARIN})
        self.assertLessEqual(self.clock.now, 10.0)

    def test_stops_waiting_after_elder_finishes(self):
        asr = FakeAsr(self.clock, [(2.0, "我沒事"), (10.0, "這段不會被收進來")])
        result = self.confirm(asr)
        self.assertEqual(result["transcript"], "我沒事")
        self.assertAlmostEqual(self.clock.now, 8.0)

    def test_speaking_time_counts_toward_timeout(self):
        speaker = FakeSpeaker(self.clock, cost=5.0)
        asr = FakeAsr(self.clock)
        self.confirm(asr, speaker, timeout_s=10.0)
        self.assertEqual(asr.waits, [5.0])

    def test_asr_error_propagates_and_stops_listening(self):
        asr = FakeAsr(self.clock, error=RuntimeError("語音辨識程式沒有在執行"))
        with self.assertRaises(RuntimeError):
            self.confirm(asr)
        self.assertFalse(asr.listening)


class IncidentWithAsrTest(unittest.TestCase):
    def run_incident(self, asr):
        clock = FakeClock()
        asr.clock = clock
        voice = VoiceLayer(AsrVoiceClient(asr, FakeSpeaker(), clock=clock))
        notifier = FakeNotifier()
        manager = IncidentManager(SimulatedPlanner(), FakeRobot(), voice, FakeLayer("肢體", responded=True), notifier)
        return manager.handle(EVENT), notifier

    def test_answer_goes_into_summary(self):
        record, notifier = self.run_incident(FakeAsr(None, [(3.0, "我右膝很痛，站不起來")]))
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


FAKE_ASR = textwrap.dedent("""
    import sys, time
    print("載入模型中...", flush=True)
    print("開始持續收音，按 Ctrl+C 停止...", flush=True)
    count = int(sys.argv[1])
    for index in range(count):
        time.sleep(0.2)
        print(f"ASR_RESULT:第{index}段", flush=True)
    if count:
        time.sleep(30)
""")


# 每段「辨識結果」就是這段錄音開始的時間，方便檢查有沒有收到問話前就開始錄的片段
FAKE_ASR_WITH_RECORDING_TIME = textwrap.dedent("""
    import time
    print("開始持續收音，按 Ctrl+C 停止...", flush=True)
    for _ in range(100):
        started = time.time()
        print(f"ASR_RECORDING:{started:.3f}", flush=True)
        time.sleep(0.3)
        print(f"ASR_RESULT:{started:.3f}", flush=True)
""")


class AsrProcessTest(unittest.TestCase):
    """用一個假的 ASR 腳本實際啟動子程序，確認輸出的讀取方式。"""

    def start(self, count):
        asr = AsrProcess([sys.executable, "-c", FAKE_ASR, str(count)])
        asr.start()
        self.addCleanup(asr.close)
        self.assertTrue(asr.wait_ready(5))
        return asr

    def test_only_keeps_results_while_listening(self):
        asr = self.start(30)
        time.sleep(0.5)  # 這段時間的結果都應該被丟掉
        asr.begin()
        first = asr.next_result(2)
        self.assertRegex(first, r"^第\d+段$")
        self.assertGreater(int(first[1:-1]), 0)
        asr.end()

    def test_drops_chunk_recorded_before_listening(self):
        asr = AsrProcess([sys.executable, "-c", FAKE_ASR_WITH_RECORDING_TIME])
        asr.start()
        self.addCleanup(asr.close)
        self.assertTrue(asr.wait_ready(5))
        time.sleep(0.45)  # 讓 begin() 落在某段錄音的中間
        asr.begin()
        listen_since = time.time()
        for _ in range(3):
            self.assertGreaterEqual(float(asr.next_result(2)), listen_since - 0.01)
        asr.end()

    def test_raises_when_process_stopped(self):
        asr = self.start(0)
        asr.begin()
        with self.assertRaises(RuntimeError):
            asr.next_result(5)

    def test_close_stops_process(self):
        asr = self.start(30)
        asr.close()
        self.assertFalse(asr.running)

    def test_missing_python_raises_os_error(self):
        with self.assertRaises(OSError):
            AsrProcess(["/沒有這個/python"]).start()


if __name__ == "__main__":
    unittest.main()
