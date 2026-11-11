"""
C1 ＋ C2 串接測試：一個指令跑完整個流程（語音用模擬，肢體用真的鏡頭）

流程：
    1. 模擬 A 組：送出跌倒時間、位置
    2. 模擬 B 組：Temi 問語音問題，你在終端機打字當作長者的回答（直接按 Enter = 沒回應）
    3. 有語音回應 → C1 開鏡頭問三題（舉雙手／動腳／要不要打電話），結果送給 C2
       無語音回應 → 不做肢體確認，C2 直接請 Temi 撥打
    4. C2 判斷緊急程度、傳送摘要；有語音時在終端機模擬聯絡人回覆（y = 已查看），逾時就請 Temi 撥打
       （Temi 用 mock_temi.py 的假 Temi，會自動回報接通或沒接）
    5. 印出最終結果，並存成 results/<事件編號>.json

使用方式（在 c2_event_report 資料夾執行）：
    python run_flow.py                     # 語音打字模擬 + C1 開鏡頭
    python run_flow.py --no-camera         # 不開鏡頭，肢體結果也用打字模擬
    python run_flow.py --ack-timeout 15    # 等「已查看」15 秒
    python run_flow.py --temi first_no_answer   # 假 Temi：第一位沒接、第二位接通（或 no_answer、connected）

C2、假 Temi 都在這個程式裡自動啟動，不用另外開終端機。
"""

import argparse
import json
import os
import sys
import threading
import time
import urllib.request
import uuid
from datetime import datetime
from http.server import ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "c1_gesture"))

import event_reporter as c2          # noqa: E402
import gesture_recognizer as c1      # noqa: E402
import mock_temi                     # noqa: E402

C2_URL = f"http://127.0.0.1:{c2.CONFIG['PORT']}"
VOICE_QUESTIONS = ["你聽得到我嗎？", "你現在感覺怎麼樣？"]


def post(path: str, data: dict) -> dict:
    req = urllib.request.Request(C2_URL + path, data=json.dumps(data, ensure_ascii=False).encode("utf-8"),
                                 headers={"Content-Type": "application/json; charset=utf-8"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def ask_input(prompt: str) -> str:
    try:
        return input(prompt).replace("﻿", "").strip()
    except EOFError:
        return ""


def start_servers(temi_mode: str):
    """在背景啟動 C2 和假 Temi"""
    c2.NOTIFIERS[:] = [c2.notify_console, c2.notify_email, c2.notify_telegram]
    threading.Thread(target=c2.run_server, daemon=True).start()
    mock_temi.MODE = temi_mode
    temi_srv = ThreadingHTTPServer(("127.0.0.1", mock_temi.PORT), mock_temi.Handler)
    threading.Thread(target=temi_srv.serve_forever, daemon=True).start()
    time.sleep(0.5)


def simulate_voice(event_id: str) -> bool:
    """模擬 B 組：問語音問題，用打字當回答；回傳長者有沒有語音回應"""
    print("\n========== 語音確認（B 組，模擬）==========")
    print("直接按 Enter 代表長者沒有回應")
    answers = []
    for q in VOICE_QUESTIONS:
        c1.speak(q)
        answers.append(ask_input("長者回答：> "))
    text = "；".join(a for a in answers if a)
    responded = bool(text)
    print(f"[B 組] 語音結果：{'有回應：「' + text + '」' if responded else '無語音回應'}")
    post("/speech", {"event_id": event_id, "responded": responded, "text": text, "language": "zh-TW"})
    return responded


def fake_gesture() -> dict:
    """不開鏡頭時，用打字模擬 C1 三題的結果"""
    print("（--no-camera：用打字模擬肢體結果）")
    arms = {"b": "both", "l": "left", "r": "right", "n": "none"}.get(
        ask_input("1. 舉雙手：b=雙手 l=只有左手 r=只有右手 n=沒舉（預設 b）> ").lower() or "b", "none")
    legs = (ask_input("2. 動腳：y=有動 n=沒動（預設 y）> ").lower() or "y") == "y"
    consent = {"y": "nod", "n": "shake_head"}.get(
        ask_input("3. 要打電話嗎：y=點頭 n=搖頭 Enter=沒反應 > ").lower(), "")
    return {"arms": arms, "legs": legs, "call_consent": consent}


def wait_for_ack(event_id: str, timeout: int):
    print(f"\n========== 模擬聯絡人（{timeout} 秒內回覆）==========")
    print("聯絡人收到摘要了嗎？輸入 y 再按 Enter = 已查看")
    print(f"不輸入（或輸入 n）= 沒查看，{timeout} 秒後 Temi 會主動撥打")

    def reader():
        while True:
            ans = ask_input("聯絡人回覆：> ").lower()
            if ans == "y":
                print(f"[聯絡人] {c2.handle_ack(event_id)}")
                return
            if ans in ("n", ""):
                if ans == "n":
                    print("[聯絡人] 沒有查看，等時間到由 Temi 撥打")
                return

    threading.Thread(target=reader, daemon=True).start()


def finish(event_id: str):
    print("\n" + c2.format_result(event_id))
    print(f"結果已存檔：{c2.save_result(event_id)}")


def wait_until_done(event_id: str, limit: float):
    """等到聯絡人已查看，或 Temi 撥打結束（接通或全部沒接），最多 limit 秒"""
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if c2.ACKS.get(event_id, {}).get("acked") or c2.CALLS.get(event_id, {}).get("done"):
            time.sleep(0.5)
            return
        time.sleep(0.3)


def main():
    ap = argparse.ArgumentParser(description="C1 + C2 串接測試（語音模擬、肢體用鏡頭）")
    ap.add_argument("--no-camera", action="store_true", help="不開鏡頭，肢體結果用打字模擬")
    ap.add_argument("--no-voice", action="store_true", help="不用電腦語音唸問題，只顯示文字")
    ap.add_argument("--seconds", type=float, default=10, help="C1 每題最多觀察秒數")
    ap.add_argument("--source", default=c1.CONFIG["SOURCE"], help="攝影機編號或影片／串流網址")
    ap.add_argument("--ack-timeout", type=int, default=30, help="等「已查看」的秒數")
    ap.add_argument("--temi", default="connected", choices=["connected", "first_no_answer", "no_answer"],
                    help="假 Temi 的接聽情況")
    ap.add_argument("--location", default="客廳", help="模擬的跌倒位置")
    args = ap.parse_args()

    c2.CONFIG["ACK_TIMEOUT_SEC"] = args.ack_timeout
    c2.CONFIG["ACK_LINK"] = False          # 不用網址，改在終端機模擬聯絡人回覆
    c1.CONFIG["C2_URL"] = C2_URL
    if args.no_voice:
        c1.CONFIG["VOICE"] = False
    start_servers(args.temi)

    event_id = uuid.uuid4().hex[:8]
    print(f"\n########## 跌倒事件 {event_id} ##########")

    # 1. 模擬 A 組
    post("/fall", {"event_id": event_id, "fall_time": datetime.now().isoformat(timespec="seconds"),
                   "location": args.location})
    print(f"[A 組] 偵測到跌倒：{args.location}（模擬）")

    # 2. 模擬 B 組
    responded = simulate_voice(event_id)

    if not responded:
        # 3b. 無語音回應：C2 已直接撥打，等假 Temi 回報
        print("\n→ 無語音回應：不做肢體確認，C2 直接請 Temi 撥打")
        wait_until_done(event_id, mock_temi.RING_SECONDS * len(c2.CONFIG["TEMI_CONTACTS"]) + 5)
        finish(event_id)
        return

    # 3a. 有語音回應：C1 肢體確認，結果送給 C2
    print("\n========== 肢體反應確認（C1）==========")
    if args.no_camera:
        results = fake_gesture()
        c1.send_to_c2(c1.to_c2_payload(event_id, results))
    else:
        c1.run_check(args.source, args.seconds, show=True, event_id=event_id)

    # 4. C2 已送出摘要，等「已查看」
    wait_for_ack(event_id, args.ack_timeout)
    wait_until_done(event_id, args.ack_timeout + mock_temi.RING_SECONDS * len(c2.CONFIG["TEMI_CONTACTS"]) + 5)
    finish(event_id)


if __name__ == "__main__":
    main()
