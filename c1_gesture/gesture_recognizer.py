"""
C1：肢體反應確認（先提出問題，再辨識長者的肢體回應）

依專題流程，只有「有語音回應」時才做肢體確認。長者已能說話，所以這裡確認的是身體能不能動，
以及長者要不要協助。依序問三題：
    1. arms         「請把兩隻手都舉起來。」            → 左右手各自有沒有舉起（both / left / right / none）
    2. legs         「請動一動你的腳。」                → 腳有沒有動
    3. call_consent 「需要幫你打電話給家人嗎？需要請點頭，不需要請搖頭。」→ nod / shake_head
問答的整段時間，同時觀察疑似受傷部位（injury_hints，年長者跌倒最常傷到手腕、肩膀、脊椎、髖部）：
    cannot_stand            一直坐在或躺在地上，站不起來（疑似髖部受傷）
    holding_wrist           一手握著另一手手腕（疑似手腕受傷）
    holding_left_shoulder   扶著左肩（疑似肩膀受傷），右肩為 holding_right_shoulder
    holding_left_hip        扶著左側腰臀（疑似髖部或腰椎受傷），右側為 holding_right_hip
    left_arm_still          左手臂幾乎沒動、右手有動（疑似左手腕或肩膀受傷），右邊為 right_arm_still
    （左右都是指長者本人的左右，不是畫面的左右；鏡頭無法診斷，這些只是「疑似」）
三題問完，把結果一起送給 C2（event_reporter.py）：
    POST http://<C2>/gesture
    {"event_id": "...", "arms": "both", "arm_raised": true, "leg_moved": true, "call_consent": "nod",
     "injury_hints": ["cannot_stand"], "posture": "sitting"}

使用方式：
    python gesture_recognizer.py demo                          # 用假資料測試辨識邏輯（不需攝影機、不需安裝套件）
    python gesture_recognizer.py camera                        # 開攝影機看辨識效果（不問問題、不送 C2）
    python gesture_recognizer.py ask                           # 三題依序問完，顯示結果
    python gesture_recognizer.py ask --event-id e001           # 三題問完，結果送給 C2
    python gesture_recognizer.py ask --purpose legs            # 只測其中一題：arms / legs / call_consent
    python gesture_recognizer.py server                        # 等待指令（port 8001），收到就開始三題確認

server 模式的介面（B 組或 Temi 在語音確認「有回應」後呼叫）：
    POST /start  {"event_id": "e001", "seconds": 10}

提問方式：電腦上用 Windows 內建語音唸出問題（沒有中文語音就只顯示文字，可用 --no-voice 關掉）。
之後接上 Temi 時，改由 Temi 唸問題，這裡只負責觀察。

需要套件：python -m pip install opencv-python mediapipe（demo 模式只用標準函式庫）
第一次執行 camera / ask / server 會自動下載 MediaPipe 姿勢模型（約 5MB）到 models/ 資料夾。

辨識原理（MediaPipe Pose 33 個關鍵點）：
    舉手：手腕沿著「臀部→肩膀」的身體方向，比肩膀高出一段距離，並維持一小段時間；左右手分開判斷。
          用身體方向而不是畫面上下，所以坐著、躺著也能判斷。
    動腳：腳踝（看不到就用膝蓋）相對臀部的位置，在短時間內移動超過「軀幹長度 × 比例」。
    點頭／搖頭：以兩耳連線建立頭部座標，追蹤鼻子相對兩耳的位置。
          左右來回擺動 → 搖頭；上下來回擺動 → 點頭。
    站不起來：身體傾斜超過 55 度 → 躺著；身體直立但腳踝／膝蓋離臀部很近 → 坐在地上。
          觀察期間大部分時間都在地上，就回報 cannot_stand（需要拍得到腳才判斷得出坐姿）。
    護著痛處：手肘彎曲、手腕貼近另一手手腕／對側肩膀／腰臀，維持 2 秒。
          手肘要彎曲，避免「手自然垂在身體旁邊」被誤判成扶著腰。
    單手不動：以肩膀中點為基準，累計兩手手腕「在動」的時間；一手持續有活動、另一手幾乎沒動。
          只舉一次手、扶一下不算，避免誤判。
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import threading
import time
import urllib.request
from collections import deque
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional

# ============================================================
# 設定（可用環境變數覆蓋）
# ============================================================
CONFIG = {
    "C2_URL": os.getenv("C2_URL", "http://127.0.0.1:8000"),   # event_reporter.py 的位址
    "SOURCE": os.getenv("CAMERA_SOURCE", "0"),                 # 攝影機編號，或影片檔／串流網址
    "OBSERVE_SECONDS": float(os.getenv("OBSERVE_SECONDS", "10")),  # 每題最多觀察幾秒
    "EARLY_STOP": os.getenv("EARLY_STOP", "1") == "1",         # 辨識到完整動作就提早進下一題
    "VOICE": os.getenv("C1_VOICE", "1") == "1",                # 用電腦語音唸出問題
    "HOST": os.getenv("HOST", "0.0.0.0"),
    "PORT": int(os.getenv("C1_PORT", "8001")),
    "MODEL_PATH": os.getenv(
        "POSE_MODEL", os.path.join(os.path.dirname(os.path.abspath(__file__)), "models", "pose_landmarker_lite.task")
    ),
    "MODEL_URL": "https://storage.googleapis.com/mediapipe-models/pose_landmarker/"
                 "pose_landmarker_lite/float16/latest/pose_landmarker_lite.task",
}

# 辨識參數（想調靈敏度改這裡）
PARAMS = {
    "MIN_VISIBILITY": 0.5,      # 關鍵點可信度低於此值就不用
    "RAISE_RATIO": 0.5,         # 手腕比肩膀高出「肩寬 × 此值」才算舉手
    "RAISE_HOLD_SEC": 0.6,      # 舉手要維持幾秒
    "LEG_MOVE_RATIO": 0.15,     # 腳踝移動超過「軀幹長度 × 此值」才算動腳
    "LEG_WINDOW_SEC": 2.0,      # 在幾秒內看腳的移動幅度
    "YAW_THRESHOLD": 0.12,      # 搖頭：鼻子左右擺動幅度（以兩耳距離為單位）
    "PITCH_THRESHOLD": 0.08,    # 點頭：鼻子上下擺動幅度（以兩耳距離為單位）
    "MIN_SWINGS": 3,            # 來回擺動幾次才算（例如 左→右→左 = 3 次）
    "SWING_WINDOW_SEC": 2.5,    # 這些擺動要在幾秒內完成
    "DOMINANCE": 1.3,           # 主要方向的擺動幅度要比另一方向大幾倍（避免亂動被誤判）
    "SMOOTHING": 0.5,           # 數值平滑（0~1，越大越平滑）
    # --- 受傷觀察：站不起來 ---
    "LYING_TILT_DEG": 55,       # 身體（臀部→肩膀）偏離垂直超過幾度算躺著
    "UPRIGHT_TILT_DEG": 35,     # 偏離垂直小於幾度算身體直立
    "STAND_ANKLE_RATIO": 0.9,   # 直立時，腳踝在臀部下方超過「軀幹長 × 此值」算站著
    "SIT_ANKLE_RATIO": 0.6,     # 小於此值算坐在地上
    "STAND_KNEE_RATIO": 0.45,   # 看不到腳踝時改用膝蓋
    "SIT_KNEE_RATIO": 0.25,
    "CANNOT_STAND_MIN_SEC": 3,  # 至少要看清楚姿勢幾秒才判斷
    "CANNOT_STAND_RATIO": 0.8,  # 看得到姿勢的時間中，有多少比例在地上才算站不起來
    # --- 受傷觀察：護著痛處 ---
    # 距離用「手掌中心」（手腕、食指、小指的平均）量，單位是肩寬
    "GUARD_WRIST_RATIO": 0.3,     # 手掌距離另一手手腕小於此值算握著手腕
    "GUARD_SHOULDER_RATIO": 0.45, # 手掌距離對側肩膀小於此值算扶著肩膀
    "GUARD_HIP_RATIO": 0.35,      # 手掌距離腰臀小於此值算扶著腰臀
    "GUARD_ELBOW_MAX_DEG": 150, # 手肘角度要小於此值（彎曲），排除手自然垂下
    "GUARD_HIP_ELBOW_MAX_DEG": 130,  # 扶腰：手肘要彎得更明顯
    "GUARD_HIP_ELBOW_OUT": 1.4,      # 扶腰：手肘離身體中線至少「半個肩寬 × 此值」（手肘往外張）
    "GUARD_HOLD_SEC": 2.0,      # 要維持幾秒
    "GUARD_GAP_SEC": 0.4,       # 中間短暫中斷（抖動、某幾幀看不到）不超過此秒數，不重新計時
    # --- 受傷觀察：單手不動 ---
    "STILL_STEP_MIN": 0.02,     # 每幀移動小於此值（肩寬為單位）當作雜訊不計
    "ARM_ACTIVE_SEC": 1.5,      # 有動的那隻手累計「在動」的時間至少幾秒（只舉一次手不算）
    "ARM_STILL_RATIO": 0.2,     # 不動的那隻手在動的時間小於有動那隻的幾倍
    "ARM_MIN_SEEN_SEC": 2.0,    # 兩隻手都要看得到幾秒以上才比較
}

GESTURE_TEXT = {
    "raise_hand": "舉手", "raise_both": "舉起雙手", "move_leg": "動腳",
    "nod": "點頭", "shake_head": "搖頭",
}
ARMS_TEXT = {"both": "雙手都舉起", "left": "只舉起左手", "right": "只舉起右手", "none": "沒有舉手"}
INJURY_TEXT = {
    "cannot_stand": "無法自行站起（疑似髖部受傷）",
    "holding_wrist": "一手握著另一手手腕（疑似手腕受傷）",
    "holding_left_shoulder": "扶著左肩（疑似左肩受傷）",
    "holding_right_shoulder": "扶著右肩（疑似右肩受傷）",
    "holding_left_hip": "扶著左側腰臀（疑似髖部或腰椎受傷）",
    "holding_right_hip": "扶著右側腰臀（疑似髖部或腰椎受傷）",
    "left_arm_still": "左手臂幾乎沒動（疑似左手腕或左肩受傷）",
    "right_arm_still": "右手臂幾乎沒動（疑似右手腕或右肩受傷）",
}
POSTURE_TEXT = {"standing": "站著", "sitting": "坐在地上", "lying": "躺著", "unknown": "無法判斷"}

# 三題肢體確認（想改問法改 prompt）：accept = 這題算哪些動作；stop_on = 看到哪個動作就提早結束
QUESTIONS = {
    "arms": {
        "prompt": "請把兩隻手都舉起來。",
        "accept": {"raise_hand", "raise_both"},
        "stop_on": {"raise_both"},
    },
    "legs": {
        "prompt": "請動一動你的腳。",
        "accept": {"move_leg"},
        "stop_on": {"move_leg"},
    },
    "call_consent": {
        "prompt": "需要幫你打電話給家人嗎？需要請點頭，不需要請搖頭。",
        "accept": {"nod", "shake_head"},
        "stop_on": {"nod", "shake_head"},
    },
}
QUESTION_ORDER = ["arms", "legs", "call_consent"]

# MediaPipe Pose 關鍵點編號
NOSE, L_EYE, R_EYE, L_EAR, R_EAR = 0, 2, 5, 7, 8
L_SHOULDER, R_SHOULDER, L_WRIST, R_WRIST, L_HIP, R_HIP = 11, 12, 15, 16, 23, 24
L_ELBOW, R_ELBOW = 13, 14
L_PINKY, R_PINKY, L_INDEX, R_INDEX = 17, 18, 19, 20
L_KNEE, R_KNEE, L_ANKLE, R_ANKLE = 25, 26, 27, 28


@dataclass
class Point:
    x: float          # 像素座標（不是 0~1，避免畫面長寬比造成角度誤差）
    y: float
    visibility: float = 1.0


# ============================================================
# 向量小工具
# ============================================================
def sub(a: Point, b: Point) -> tuple[float, float]:
    return a.x - b.x, a.y - b.y


def mid(a: Point, b: Point) -> Point:
    return Point((a.x + b.x) / 2, (a.y + b.y) / 2, min(a.visibility, b.visibility))


def norm(v: tuple[float, float]) -> float:
    return math.hypot(v[0], v[1])


def unit(v: tuple[float, float]) -> tuple[float, float]:
    n = norm(v)
    return (v[0] / n, v[1] / n) if n > 1e-6 else (0.0, 0.0)


def dot(a: tuple[float, float], b: tuple[float, float]) -> float:
    return a[0] * b[0] + a[1] * b[1]


def angle_deg(a: Point, center: Point, b: Point) -> float:
    """center 這個關節的角度（例如肩膀-手肘-手腕 → 手肘角度），180 度 = 打直"""
    u, v = unit(sub(a, center)), unit(sub(b, center))
    return math.degrees(math.acos(max(-1.0, min(1.0, dot(u, v)))))


# ============================================================
# 擺動偵測：找數值「來回」的次數（之字形偵測）
# ============================================================
class SwingCounter:
    def __init__(self, threshold: float, window: float):
        self.threshold = threshold
        self.window = window
        self.direction = 0          # +1 上升中，-1 下降中，0 還沒開始
        self.hi = self.lo = None    # 方向未定時的最高、最低值
        self.extreme = 0.0          # 目前方向上的極值
        self.swings: deque[float] = deque()   # 每次轉向的時間

    def reset(self):
        self.direction, self.hi, self.lo = 0, None, None
        self.swings.clear()

    def update(self, v: float, t: float) -> int:
        thr = self.threshold
        if self.direction == 0:
            self.hi = v if self.hi is None else max(self.hi, v)
            self.lo = v if self.lo is None else min(self.lo, v)
            if v - self.lo >= thr:
                self.direction, self.extreme = 1, v
                self.swings.append(t)
            elif self.hi - v >= thr:
                self.direction, self.extreme = -1, v
                self.swings.append(t)
        elif self.direction == 1:
            if v > self.extreme:
                self.extreme = v
            elif self.extreme - v >= thr:
                self.direction, self.extreme = -1, v
                self.swings.append(t)
        else:
            if v < self.extreme:
                self.extreme = v
            elif v - self.extreme >= thr:
                self.direction, self.extreme = 1, v
                self.swings.append(t)
        while self.swings and t - self.swings[0] > self.window:
            self.swings.popleft()
        return len(self.swings)


# ============================================================
# 肢體辨識器：每一幀丟關鍵點進來，回傳這一幀新辨識到的動作
# ============================================================
class GestureDetector:
    def __init__(self, params: Optional[dict] = None):
        self.p = dict(PARAMS, **(params or {}))
        self.raise_since: dict[str, Optional[float]] = {"left": None, "right": None}
        self.arms_held: set[str] = set()          # 觀察期間「有成功舉起」的手
        self.leg_hist: deque[tuple[float, dict]] = deque()
        self.yaw_counter = SwingCounter(self.p["YAW_THRESHOLD"], self.p["SWING_WINDOW_SEC"])
        self.pitch_counter = SwingCounter(self.p["PITCH_THRESHOLD"], self.p["SWING_WINDOW_SEC"])
        self.yaw_hist: deque[tuple[float, float]] = deque()
        self.pitch_hist: deque[tuple[float, float]] = deque()
        self.yaw_s: Optional[float] = None
        self.pitch_s: Optional[float] = None
        self.detected: list[str] = []     # 整段觀察累積辨識到的動作（不重複，依出現順序）
        self.debug: dict = {}             # 給畫面顯示用

    def _ok(self, pt: Optional[Point]) -> bool:
        return pt is not None and pt.visibility >= self.p["MIN_VISIBILITY"]

    def _body_up(self, lm: dict[int, Point]) -> tuple[float, float]:
        ls, rs, lh, rh = lm.get(L_SHOULDER), lm.get(R_SHOULDER), lm.get(L_HIP), lm.get(R_HIP)
        if all(self._ok(p) for p in (ls, rs, lh, rh)):
            return unit(sub(mid(ls, rs), mid(lh, rh)))   # 臀部 → 肩膀 = 身體的「上」
        return (0.0, -1.0)                               # 看不到臀部就用畫面的上方

    # ---------- 舉手（左右分開） ----------
    def _hands_raised(self, lm: dict[int, Point]) -> dict[str, bool]:
        out = {"left": False, "right": False}
        ls, rs = lm.get(L_SHOULDER), lm.get(R_SHOULDER)
        if not (self._ok(ls) and self._ok(rs)):
            return out
        shoulder_w = norm(sub(ls, rs))
        if shoulder_w < 1e-3:
            return out
        up = self._body_up(lm)
        for side, wrist_id, shoulder in (("left", L_WRIST, ls), ("right", R_WRIST, rs)):
            w = lm.get(wrist_id)
            if self._ok(w):
                score = dot(sub(w, shoulder), up) / shoulder_w
                self.debug[f"hand_{side}"] = score
                out[side] = score >= self.p["RAISE_RATIO"]
        return out

    # ---------- 動腳 ----------
    def _leg_moved(self, lm: dict[int, Point], t: float) -> bool:
        ls, rs, lh, rh = lm.get(L_SHOULDER), lm.get(R_SHOULDER), lm.get(L_HIP), lm.get(R_HIP)
        if not all(self._ok(p) for p in (ls, rs, lh, rh)):
            return False
        hip = mid(lh, rh)
        torso = norm(sub(mid(ls, rs), hip))
        if torso < 1e-3:
            return False
        pts = {}
        for name, ids in (("left", (L_ANKLE, L_KNEE)), ("right", (R_ANKLE, R_KNEE))):
            p = next((lm.get(i) for i in ids if self._ok(lm.get(i))), None)
            if p is not None:
                pts[name] = ((p.x - hip.x) / torso, (p.y - hip.y) / torso)   # 相對臀部，人整個移動不算
        if not pts:
            return False
        self.leg_hist.append((t, pts))
        while self.leg_hist and t - self.leg_hist[0][0] > self.p["LEG_WINDOW_SEC"]:
            self.leg_hist.popleft()
        best = 0.0
        for side in ("left", "right"):
            xs = [h[side][0] for _, h in self.leg_hist if side in h]
            ys = [h[side][1] for _, h in self.leg_hist if side in h]
            if xs:
                best = max(best, math.hypot(max(xs) - min(xs), max(ys) - min(ys)))
        self.debug["leg"] = best
        return best >= self.p["LEG_MOVE_RATIO"]

    # ---------- 頭部方向 ----------
    def _head_pose(self, lm: dict[int, Point]) -> Optional[tuple[float, float]]:
        """回傳 (yaw, pitch)：鼻子相對兩耳中點的偏移，以兩耳距離為單位、以兩耳連線為座標軸"""
        nose, le, ree = lm.get(NOSE), lm.get(L_EAR), lm.get(R_EAR)
        if not (self._ok(nose) and self._ok(le) and self._ok(ree)):
            return None
        ear_vec = sub(le, ree)
        ear_d = norm(ear_vec)
        if ear_d < 1e-3:
            return None
        x_axis = unit(ear_vec)                 # 沿兩耳方向（左右）
        y_axis = (-x_axis[1], x_axis[0])       # 垂直兩耳方向（上下），躺著時也會跟著轉
        off = sub(nose, mid(le, ree))
        return dot(off, x_axis) / ear_d, dot(off, y_axis) / ear_d

    def _smooth(self, prev: Optional[float], v: float) -> float:
        a = self.p["SMOOTHING"]
        return v if prev is None else a * prev + (1 - a) * v

    @staticmethod
    def _range(hist: deque, t: float, window: float) -> float:
        while hist and t - hist[0][0] > window:
            hist.popleft()
        vals = [v for _, v in hist]
        return (max(vals) - min(vals)) if vals else 0.0

    def _add(self, g: str, new: list[str]):
        if g not in self.detected:
            self.detected.append(g)
            new.append(g)

    def update(self, lm: Optional[dict[int, Point]], t: float) -> list[str]:
        """lm：{關鍵點編號: Point}，沒偵測到人就傳 None；t：秒。回傳這一幀新辨識到的動作。"""
        new: list[str] = []
        if not lm:
            self.raise_since = {"left": None, "right": None}
            return new

        # 舉手：左右手各自要維持一段時間，避免揮過去就算
        raised = self._hands_raised(lm)
        holding = set()
        for side, up in raised.items():
            if not up:
                self.raise_since[side] = None
                continue
            if self.raise_since[side] is None:
                self.raise_since[side] = t
            if t - self.raise_since[side] >= self.p["RAISE_HOLD_SEC"]:
                holding.add(side)
                self.arms_held.add(side)
        if holding:
            self._add("raise_hand", new)
        if holding == {"left", "right"}:
            self._add("raise_both", new)

        # 動腳
        if self._leg_moved(lm, t):
            self._add("move_leg", new)

        # 點頭／搖頭
        hp = self._head_pose(lm)
        if hp is None:
            return new
        self.yaw_s = self._smooth(self.yaw_s, hp[0])
        self.pitch_s = self._smooth(self.pitch_s, hp[1])
        win = self.p["SWING_WINDOW_SEC"]
        self.yaw_hist.append((t, self.yaw_s))
        self.pitch_hist.append((t, self.pitch_s))
        yaw_range = self._range(self.yaw_hist, t, win)
        pitch_range = self._range(self.pitch_hist, t, win)
        yaw_swings = self.yaw_counter.update(self.yaw_s, t)
        pitch_swings = self.pitch_counter.update(self.pitch_s, t)
        self.debug.update(yaw=self.yaw_s, pitch=self.pitch_s, yaw_sw=yaw_swings, pitch_sw=pitch_swings)

        # 擺動幅度要「相對」另一方向明顯，才算數（以各自門檻正規化後比較）
        yaw_score = yaw_range / self.p["YAW_THRESHOLD"]
        pitch_score = pitch_range / self.p["PITCH_THRESHOLD"]
        dom = self.p["DOMINANCE"]
        if yaw_swings >= self.p["MIN_SWINGS"] and yaw_score > dom * pitch_score:
            self._add("shake_head", new)
            self.yaw_counter.reset()
            self.pitch_counter.reset()
        elif pitch_swings >= self.p["MIN_SWINGS"] and pitch_score > dom * yaw_score:
            self._add("nod", new)
            self.yaw_counter.reset()
            self.pitch_counter.reset()
        return new

    # ---------- 把觀察結果整理成每一題的答案 ----------
    def arms_result(self) -> str:
        if self.arms_held >= {"left", "right"}:
            return "both"
        if self.arms_held:
            return next(iter(self.arms_held))
        return "none"

    def answer(self, purpose: str):
        if purpose == "arms":
            return self.arms_result()
        if purpose == "legs":
            return "move_leg" in self.detected
        if purpose == "call_consent":
            return next((g for g in self.detected if g in ("nod", "shake_head")), "")
        raise ValueError(purpose)


def answer_text(purpose: str, ans) -> str:
    if purpose == "arms":
        return ARMS_TEXT[ans]
    if purpose == "legs":
        return "有動腳" if ans else "沒有動腳"
    return {"nod": "點頭（需要打電話）", "shake_head": "搖頭（不需要打電話）"}.get(ans, "沒有點頭或搖頭")


# ============================================================
# 受傷部位觀察：站不起來／護著痛處／單手不動（三題問答期間持續觀察）
# ============================================================
# 每隻手可能「扶著」的部位：(目標關鍵點, 回報代碼, 距離門檻參數)
GUARD_TARGETS = {
    L_WRIST: [(R_WRIST, "holding_wrist", "GUARD_WRIST_RATIO"),
              (R_SHOULDER, "holding_right_shoulder", "GUARD_SHOULDER_RATIO"),
              (L_HIP, "holding_left_hip", "GUARD_HIP_RATIO"), (R_HIP, "holding_right_hip", "GUARD_HIP_RATIO")],
    R_WRIST: [(L_WRIST, "holding_wrist", "GUARD_WRIST_RATIO"),
              (L_SHOULDER, "holding_left_shoulder", "GUARD_SHOULDER_RATIO"),
              (L_HIP, "holding_left_hip", "GUARD_HIP_RATIO"), (R_HIP, "holding_right_hip", "GUARD_HIP_RATIO")],
}
ARMS = ((L_WRIST, L_ELBOW, L_SHOULDER), (R_WRIST, R_ELBOW, R_SHOULDER))
HAND_POINTS = {L_WRIST: (L_WRIST, L_INDEX, L_PINKY), R_WRIST: (R_WRIST, R_INDEX, R_PINKY)}
# 成對的部位：一邊被手擋住時，用另一邊＋上次看到的兩點距離推回來
PAIRS = ((L_SHOULDER, R_SHOULDER), (L_HIP, R_HIP))


class InjuryObserver:
    def __init__(self, params: Optional[dict] = None):
        self.p = dict(PARAMS, **(params or {}))
        self.last_t: Optional[float] = None
        self.posture = "unknown"                                   # 目前這一幀的姿勢
        self.posture_time = {"standing": 0.0, "sitting": 0.0, "lying": 0.0}
        self.guard_target: dict[int, Optional[str]] = {L_WRIST: None, R_WRIST: None}
        self.guard_since: dict[int, float] = {}
        self.guard_last: dict[int, float] = {}                     # 最後一次看到扶著的時間
        self.pair_vec: dict[tuple[int, int], tuple[float, float]] = {}  # 成對部位上次的相對位置
        self.wrist_pos: dict[int, Optional[tuple[float, float]]] = {L_WRIST: None, R_WRIST: None}
        self.wrist_move = {L_WRIST: 0.0, R_WRIST: 0.0}             # 累計「在動」的秒數
        self.wrist_seen = {L_WRIST: 0.0, R_WRIST: 0.0}             # 看得到的時間
        self.hints: list[str] = []                                 # 護著痛處（觀察中即時產生）
        self.debug: dict = {}

    def _ok(self, pt: Optional[Point]) -> bool:
        return pt is not None and pt.visibility >= self.p["MIN_VISIBILITY"]

    # ---------- 姿勢：站著／坐在地上／躺著 ----------
    def _posture(self, lm: dict[int, Point]) -> str:
        ls, rs, lh, rh = (lm.get(i) for i in (L_SHOULDER, R_SHOULDER, L_HIP, R_HIP))
        if not all(self._ok(x) for x in (ls, rs, lh, rh)):
            return "unknown"
        hip = mid(lh, rh)
        torso = sub(mid(ls, rs), hip)
        torso_len = norm(torso)
        if torso_len < 1e-3:
            return "unknown"
        up = unit(torso)
        tilt = math.degrees(math.acos(max(-1.0, min(1.0, -up[1]))))   # 與畫面垂直方向的夾角
        if tilt >= self.p["LYING_TILT_DEG"]:
            return "lying"
        if tilt > self.p["UPRIGHT_TILT_DEG"]:
            return "unknown"                                          # 半躺、正在起身等
        # 身體直立：看腳踝（或膝蓋）在臀部下方多遠，分辨站著還是坐在地上
        for ids, stand_r, sit_r in (((L_ANKLE, R_ANKLE), "STAND_ANKLE_RATIO", "SIT_ANKLE_RATIO"),
                                    ((L_KNEE, R_KNEE), "STAND_KNEE_RATIO", "SIT_KNEE_RATIO")):
            pts = [lm.get(i) for i in ids if self._ok(lm.get(i))]
            if not pts:
                continue
            leg = Point(sum(q.x for q in pts) / len(pts), sum(q.y for q in pts) / len(pts))
            extent = dot(sub(hip, leg), up) / torso_len
            if extent >= self.p[stand_r]:
                return "standing"
            if extent < self.p[sit_r]:
                return "sitting"
            return "unknown"
        return "unknown"                                              # 拍不到腳，無法判斷

    # ---------- 護著痛處 ----------
    def _fill_occluded(self, lm: dict[int, Point]) -> dict[int, Point]:
        """手扶在肩膀／腰上時，那個點常被手擋住；用另一邊＋上次的相對位置補回來"""
        lm = dict(lm)
        for a, b in PAIRS:
            pa, pb = lm.get(a), lm.get(b)
            ok_a, ok_b = self._ok(pa), self._ok(pb)
            vec = self.pair_vec.get((a, b))
            if ok_a and ok_b:
                self.pair_vec[(a, b)] = sub(pb, pa)
            elif ok_a and vec:
                lm[b] = Point(pa.x + vec[0], pa.y + vec[1], self.p["MIN_VISIBILITY"])
            elif ok_b and vec:
                lm[a] = Point(pb.x - vec[0], pb.y - vec[1], self.p["MIN_VISIBILITY"])
        return lm

    def _hand(self, lm: dict[int, Point], wrist_id: int) -> Optional[Point]:
        """手掌中心：手腕、食指、小指中看得到的取平均（扶東西時貼著的是手掌，不是手腕）"""
        pts = [lm.get(i) for i in HAND_POINTS[wrist_id] if self._ok(lm.get(i))]
        if not pts:
            return None
        return Point(sum(q.x for q in pts) / len(pts), sum(q.y for q in pts) / len(pts))

    def _guarding(self, lm: dict[int, Point], wrist_id: int, elbow_id: int, shoulder_id: int,
                  shoulder_w: float) -> Optional[str]:
        hand, e, s = self._hand(lm, wrist_id), lm.get(elbow_id), lm.get(shoulder_id)
        if not (hand and self._ok(e) and self._ok(s)):
            return None
        w = lm.get(wrist_id) if self._ok(lm.get(wrist_id)) else hand
        if angle_deg(s, e, w) > self.p["GUARD_ELBOW_MAX_DEG"]:
            return None                                               # 手臂打直（自然垂下），不算
        elbow_angle = angle_deg(s, e, w)
        # 手肘往外張開的程度：手肘離身體中線的距離（以半個肩寬為單位）；手放腿上、自然垂下時約 1
        ls, rs = lm[L_SHOULDER], lm[R_SHOULDER]
        center, axis = mid(ls, rs), unit(sub(ls, rs))
        elbow_out = abs(dot(sub(e, center), axis)) / (shoulder_w / 2)
        hip_ok = (elbow_angle <= self.p["GUARD_HIP_ELBOW_MAX_DEG"]
                  and elbow_out >= self.p["GUARD_HIP_ELBOW_OUT"])
        best, best_score = None, 1.0
        for target_id, code, ratio_key in GUARD_TARGETS[wrist_id]:
            if ratio_key == "GUARD_HIP_RATIO" and not hip_ok:
                continue                                              # 扠腰要手肘彎、往外張
            tg = lm.get(target_id)
            if self._ok(tg):
                score = norm(sub(hand, tg)) / shoulder_w / self.p[ratio_key]   # < 1 代表在門檻內
                if score < best_score:
                    best, best_score = code, score
        return best

    def update(self, lm: Optional[dict[int, Point]], t: float) -> list[str]:
        """回傳這一幀新產生的提示（護著痛處）；站不起來、單手不動在 finish() 才判斷"""
        dt = 0.0 if self.last_t is None else min(max(t - self.last_t, 0.0), 0.5)
        self.last_t = t
        new: list[str] = []
        if not lm:
            self.posture = "unknown"
            return new
        lm = self._fill_occluded(lm)
        ls, rs = lm.get(L_SHOULDER), lm.get(R_SHOULDER)
        if not (self._ok(ls) and self._ok(rs)):
            return new
        shoulder_w = norm(sub(ls, rs))
        if shoulder_w < 1e-3:
            return new

        self.posture = self._posture(lm)
        if self.posture in self.posture_time:
            self.posture_time[self.posture] += dt

        center = mid(ls, rs)
        for wrist_id, elbow_id, shoulder_id in ARMS:
            # 護著痛處：同一個部位要持續 GUARD_HOLD_SEC 秒
            code = self._guarding(lm, wrist_id, elbow_id, shoulder_id, shoulder_w)
            cur = self.guard_target[wrist_id]
            if code:
                self.guard_last[wrist_id] = t
            elif cur and t - self.guard_last.get(wrist_id, t) <= self.p["GUARD_GAP_SEC"]:
                code = cur                                            # 短暫中斷：當作還在扶著
            if code != cur:
                self.guard_target[wrist_id] = code
                self.guard_since[wrist_id] = t
            elif code and t - self.guard_since[wrist_id] >= self.p["GUARD_HOLD_SEC"] and code not in self.hints:
                self.hints.append(code)
                new.append(code)

            # 單手不動：手腕相對肩膀中點的移動（扣掉整個人的移動）
            w = lm.get(wrist_id)
            if not self._ok(w):
                continue
            rel = ((w.x - center.x) / shoulder_w, (w.y - center.y) / shoulder_w)
            prev = self.wrist_pos[wrist_id]
            if prev is not None:
                a = self.p["SMOOTHING"]
                rel = (a * prev[0] + (1 - a) * rel[0], a * prev[1] + (1 - a) * rel[1])
                if math.hypot(rel[0] - prev[0], rel[1] - prev[1]) >= self.p["STILL_STEP_MIN"]:
                    self.wrist_move[wrist_id] += dt
            self.wrist_pos[wrist_id] = rel
            self.wrist_seen[wrist_id] += dt

        self.debug.update(posture=self.posture, move_l=self.wrist_move[L_WRIST], move_r=self.wrist_move[R_WRIST])
        return new

    def main_posture(self) -> str:
        known = sum(self.posture_time.values())
        if known < self.p["CANNOT_STAND_MIN_SEC"]:
            return "unknown"
        return max(self.posture_time, key=self.posture_time.get)

    def finish(self) -> list[str]:
        """觀察結束時呼叫，回傳所有提示"""
        hints = list(self.hints)
        known = sum(self.posture_time.values())
        down = self.posture_time["sitting"] + self.posture_time["lying"]
        if known >= self.p["CANNOT_STAND_MIN_SEC"] and down >= self.p["CANNOT_STAND_RATIO"] * known:
            hints.insert(0, "cannot_stand")
        if min(self.wrist_seen.values()) >= self.p["ARM_MIN_SEEN_SEC"]:
            ml, mr = self.wrist_move[L_WRIST], self.wrist_move[R_WRIST]
            ratio = self.p["ARM_STILL_RATIO"]
            if mr >= self.p["ARM_ACTIVE_SEC"] and ml < ratio * mr:
                hints.append("left_arm_still")
            elif ml >= self.p["ARM_ACTIVE_SEC"] and mr < ratio * ml:
                hints.append("right_arm_still")
        return hints


def print_injury(hints: list[str], posture: str):
    print("疑似受傷 → " + ("、".join(INJURY_TEXT.get(h, h) for h in hints) or "沒有觀察到"))
    print("姿勢 → " + POSTURE_TEXT.get(posture, posture))


# ============================================================
# 提問（電腦語音）與把結果送給 C2
# ============================================================
def speak(text: str) -> None:
    """用 Windows 內建語音唸出問題；失敗（例如沒有中文語音、非 Windows）就只顯示文字"""
    print(f"\n🔊 Temi：「{text}」")
    if not CONFIG["VOICE"] or sys.platform != "win32":
        return
    import subprocess
    script = (
        "Add-Type -AssemblyName System.Speech;"
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer;"
        "$v = $s.GetInstalledVoices() | Where-Object { $_.VoiceInfo.Culture.Name -like 'zh-*' } | Select-Object -First 1;"
        "if ($v) { $s.SelectVoice($v.VoiceInfo.Name); $s.Speak($env:C1_SPEAK_TEXT) }"
    )
    try:
        subprocess.run(["powershell", "-NoProfile", "-Command", script], timeout=20,
                       env=dict(os.environ, C1_SPEAK_TEXT=text), capture_output=True)
    except Exception as e:
        print(f"[C1] 語音播放失敗，只顯示文字：{e}")


def to_c2_payload(event_id: str, results: dict, injury_hints: Optional[list[str]] = None,
                  posture: str = "unknown") -> dict:
    arms = results.get("arms", "none")
    return {
        "event_id": event_id,
        "arms": arms,
        "arm_raised": arms != "none",
        "leg_moved": bool(results.get("legs", False)),
        "call_consent": results.get("call_consent", ""),
        "injury_hints": injury_hints or [],     # 疑似受傷部位（見檔案開頭說明）
        "posture": posture,                     # standing / sitting / lying / unknown
    }


def send_to_c2(payload: dict) -> Optional[dict]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(CONFIG["C2_URL"].rstrip("/") + "/gesture", data=body,
                                 headers={"Content-Type": "application/json; charset=utf-8"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            result = json.loads(resp.read().decode("utf-8"))
        print(f"[C1] 已送給 C2：{payload} → {result.get('message') or result.get('status')}")
        return result
    except Exception as e:
        print(f"[C1] 送給 C2 失敗（C2 沒開或網路不通）：{e}")
        return None


# ============================================================
# 攝影機 + MediaPipe
# ============================================================
def ensure_model() -> str:
    path = CONFIG["MODEL_PATH"]
    if not os.path.exists(path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        print(f"[C1] 第一次執行，下載姿勢模型到 {path} …")
        urllib.request.urlretrieve(CONFIG["MODEL_URL"], path)
    return path


class PoseCamera:
    """開攝影機、跑 MediaPipe Pose，每次 read() 回傳 (畫面, 關鍵點 dict 或 None)"""

    def __init__(self, source: str):
        try:
            import cv2
            import mediapipe as mp
            from mediapipe.tasks import python as mp_python
            from mediapipe.tasks.python import vision
        except ImportError as e:
            sys.exit(f"缺少套件：{e}\n請先執行：python -m pip install opencv-python mediapipe")
        self.cv2, self.mp = cv2, mp
        src = int(source) if str(source).isdigit() else source
        self.cap = cv2.VideoCapture(src)
        if not self.cap.isOpened():
            raise RuntimeError(f"無法開啟攝影機／影片：{source}")
        # MediaPipe 打不開含中文的路徑，所以先讀進記憶體再交給它
        with open(ensure_model(), "rb") as f:
            model_bytes = f.read()
        options = vision.PoseLandmarkerOptions(
            base_options=mp_python.BaseOptions(model_asset_buffer=model_bytes),
            running_mode=vision.RunningMode.VIDEO,
            num_poses=1,
        )
        self.landmarker = vision.PoseLandmarker.create_from_options(options)
        self.t0 = time.monotonic()
        self.last_ts = -1

    def read(self):
        ok, frame = self.cap.read()
        if not ok:
            return None, None
        h, w = frame.shape[:2]
        rgb = self.cv2.cvtColor(frame, self.cv2.COLOR_BGR2RGB)
        ts = int((time.monotonic() - self.t0) * 1000)
        ts = max(ts, self.last_ts + 1)          # MediaPipe 要求時間戳嚴格遞增
        self.last_ts = ts
        result = self.landmarker.detect_for_video(self.mp.Image(image_format=self.mp.ImageFormat.SRGB, data=rgb), ts)
        if not result.pose_landmarks:
            return frame, None
        lm = {i: Point(p.x * w, p.y * h, p.visibility if p.visibility is not None else 1.0)
              for i, p in enumerate(result.pose_landmarks[0])}
        return frame, lm

    def close(self):
        self.cap.release()
        self.landmarker.close()


class SimCamera:
    """模擬鏡頭：不開攝影機、不需要 MediaPipe，依情境即時產生假的人體關鍵點（給串接測試用）。
    辨識、受傷觀察、送給 C2 都走和真鏡頭一樣的程式。用法：--source sim:<情境>，情境見 SIM_SCENARIOS。"""
    FPS = 15

    def __init__(self, scenario: str):
        if scenario not in SIM_SCENARIOS:
            raise RuntimeError(f"沒有這個模擬情境：{scenario}（可用：{', '.join(SIM_SCENARIOS)}）")
        self.scenario = scenario
        self.cv2 = None                       # 沒有畫面可以顯示
        self.t0 = time.monotonic()
        self.purpose = ""
        self.q_start = self.t0

    def set_purpose(self, purpose: str):
        """開始問新的一題時呼叫，假人會照這題做動作"""
        self.purpose, self.q_start = purpose, time.monotonic()

    def read(self):
        time.sleep(1 / self.FPS)
        t = time.monotonic() - self.q_start
        return "sim", SIM_SCENARIOS[self.scenario]["pose"](self.purpose, t)

    def close(self):
        pass


def open_camera(source: str):
    """source 是 sim:<情境> 就用模擬鏡頭，否則開真的攝影機"""
    if str(source).startswith("sim:"):
        return SimCamera(str(source)[4:])
    return PoseCamera(source)


def draw_overlay(cv2, frame, lm, det: GestureDetector, remaining: Optional[float], title: str = "",
                 inj: Optional[InjuryObserver] = None):
    if lm:
        for i in (NOSE, L_EAR, R_EAR, L_SHOULDER, R_SHOULDER, L_ELBOW, R_ELBOW, L_WRIST, R_WRIST,
                  L_HIP, R_HIP, L_KNEE, R_KNEE, L_ANKLE, R_ANKLE):
            p = lm.get(i)
            if p and p.visibility >= det.p["MIN_VISIBILITY"]:
                cv2.circle(frame, (int(p.x), int(p.y)), 5, (0, 255, 0), -1)
    # cv2.putText 不支援中文，畫面上用英文
    lines = [title] if title else []
    lines.append(f"detected: {', '.join(det.detected) or '-'}")
    d = det.debug
    if "yaw" in d:
        lines.append(f"yaw {d['yaw']:+.2f} ({d['yaw_sw']})  pitch {d['pitch']:+.2f} ({d['pitch_sw']})")
    hands = [f"{s} {d['hand_' + s]:+.2f}" for s in ("left", "right") if f"hand_{s}" in d]
    if hands:
        lines.append("hand " + "  ".join(hands))
    if "leg" in d:
        lines.append(f"leg {d['leg']:.2f}")
    if inj is not None:
        lines.append(f"injury: {', '.join(inj.hints) or '-'}")
        di = inj.debug
        if "posture" in di:
            lines.append(f"posture {di['posture']}  arm move L {di['move_l']:.1f}s R {di['move_r']:.1f}s")
    if remaining is not None:
        lines.append(f"time left {remaining:.1f}s")
    for k, text in enumerate(lines):
        cv2.putText(frame, text, (10, 30 + 28 * k), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 255), 2)


def observe(cam: PoseCamera, seconds: Optional[float], show: bool = True, purpose: str = "",
            inj: Optional[InjuryObserver] = None) -> GestureDetector:
    """觀察 seconds 秒（None = 一直看到按 q）；有 purpose 時只顯示該題算的動作，看到完整動作就提早結束。
    inj：受傷觀察器，三題共用同一個，所以整段問答時間都會累計。"""
    cv2 = cam.cv2
    show = show and cv2 is not None            # 模擬鏡頭沒有畫面
    if hasattr(cam, "set_purpose"):
        cam.set_purpose(purpose)
    det = GestureDetector()
    q = QUESTIONS.get(purpose)
    start = time.monotonic()
    while True:
        now = time.monotonic() - start
        if seconds is not None and now >= seconds:
            break
        frame, lm = cam.read()
        if frame is None:
            print("[C1] 影像結束")
            break
        for g in det.update(lm, now):
            if q is None or g in q["accept"]:
                print(f"[C1] {now:5.1f}s 辨識到：{GESTURE_TEXT.get(g, g)}（{g}）")
        if inj is not None:
            # 用相機的時間軸，三題之間的時間才會連續
            for h in inj.update(lm, time.monotonic() - cam.t0):
                print(f"[C1] {now:5.1f}s 觀察到：{INJURY_TEXT.get(h, h)}（{h}）")
        if show:
            draw_overlay(cv2, frame, lm, det, None if seconds is None else seconds - now, purpose, inj)
            cv2.imshow("C1 gesture", frame)
            if cv2.waitKey(1) & 0xFF == ord("q"):
                break
        if q and CONFIG["EARLY_STOP"] and seconds is not None and set(det.detected) & q["stop_on"]:
            time.sleep(0.3)
            break
    return det


def ask_one(cam: PoseCamera, purpose: str, seconds: float, show: bool, inj: Optional[InjuryObserver] = None):
    q = QUESTIONS[purpose]
    speak(q["prompt"])
    det = observe(cam, seconds, show=show, purpose=purpose, inj=inj)
    ans = det.answer(purpose)
    print(f"[C1] 回應：{answer_text(purpose, ans)}")
    return ans


def run_check(source: str, seconds: float, show: bool = True, purposes: Optional[list[str]] = None,
              event_id: Optional[str] = None) -> dict:
    """依序提出問題並觀察，回傳 {purpose: 答案}；有 event_id 就把三題結果送給 C2"""
    purposes = purposes or QUESTION_ORDER
    cam = open_camera(source)
    inj = InjuryObserver()
    results: dict = {}
    try:
        for purpose in purposes:
            results[purpose] = ask_one(cam, purpose, seconds, show, inj)
    finally:
        cam.close()
        if show and cam.cv2 is not None:
            cam.cv2.destroyAllWindows()
    hints, posture = inj.finish(), inj.main_posture()
    print("\n===== 肢體確認結果 =====")
    for purpose, ans in results.items():
        print(f"{QUESTIONS[purpose]['prompt']} → {answer_text(purpose, ans)}")
    print_injury(hints, posture)
    if event_id:
        send_to_c2(to_c2_payload(event_id, results, hints, posture))
    return results


# ============================================================
# server 模式：語音確認「有回應」後，由 B 組／Temi 叫我開始
# ============================================================
busy = threading.Lock()


def run_observation(event_id: str, seconds: float, show: bool):
    with busy:
        print(f"\n[C1] 事件 {event_id}：開始肢體確認")
        try:
            run_check(CONFIG["SOURCE"], seconds, show=show, event_id=event_id)
        except Exception as e:
            print(f"[C1] 觀察失敗：{e}")
            send_to_c2(to_c2_payload(event_id, {}))


def make_handler(show: bool):
    class Handler(BaseHTTPRequestHandler):
        def _reply(self, code: int, obj: dict):
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            try:
                length = int(self.headers.get("Content-Length", 0))
                data = json.loads(self.rfile.read(length) or b"{}")
                if self.path.rstrip("/") != "/start":
                    return self._reply(404, {"error": "unknown path"})
                event_id = data.get("event_id")
                if not event_id:
                    return self._reply(400, {"error": "缺少 event_id"})
                if busy.locked():
                    return self._reply(409, {"error": "正在確認其他事件"})
                seconds = float(data.get("seconds", CONFIG["OBSERVE_SECONDS"]))
                threading.Thread(target=run_observation, args=(event_id, seconds, show), daemon=True).start()
                self._reply(200, {"event_id": event_id, "message": "開始肢體確認"})
            except Exception as e:
                self._reply(400, {"error": str(e)})

        def log_message(self, *args):
            pass

    return Handler


def run_server(show: bool):
    srv = ThreadingHTTPServer((CONFIG["HOST"], CONFIG["PORT"]), make_handler(show))
    print(f"C1 肢體確認伺服器啟動：http://{CONFIG['HOST']}:{CONFIG['PORT']}/start")
    srv.serve_forever()


# ============================================================
# demo：用假關鍵點測試辨識邏輯（不需攝影機）
# ============================================================
def fake_pose(t: float, yaw: float = 0.0, pitch: float = 0.0, hand_up: bool = False,
              both_up: bool = False, leg: float = 0.0, lying: bool = False, sitting: bool = False,
              hold: Optional[str] = None, wave: Optional[str] = None, left_up: bool = False) -> dict[int, Point]:
    """產生一個面向鏡頭的假人（本人左邊在畫面右邊）：
        yaw / pitch：頭部偏移（以兩耳距離為單位）；leg：右腳踝位移（像素）
        lying：整個人轉 90 度躺著；sitting：坐在地上（腳朝鏡頭）
        hold：wrist（左手握右手腕）、right_shoulder（左手扶右肩）、right_hip（右手扠右腰）
        wave：left / right 那隻手持續前後揮動"""
    ear_d, shoulder_w = 60.0, 160.0
    pts = {  # 站姿、面向鏡頭，以 (0,0) 為肩膀中點；y 往下為正
        L_EAR: (ear_d / 2, -120), R_EAR: (-ear_d / 2, -120),
        NOSE: (yaw * ear_d, -120 + 5 + pitch * ear_d),
        L_SHOULDER: (shoulder_w / 2, 0), R_SHOULDER: (-shoulder_w / 2, 0),
        L_ELBOW: (95, 100), R_ELBOW: (-95, 100),          # 手自然垂下（手肘打直）
        L_HIP: (60, 250), R_HIP: (-60, 250),
        L_WRIST: (90, 200), R_WRIST: (-90, 200),
        L_KNEE: (60, 400), R_KNEE: (-60, 400),
        L_ANKLE: (60, 540), R_ANKLE: (-60 + leg, 540),
    }
    if sitting:
        pts.update({L_KNEE: (60, 300), R_KNEE: (-60, 300), L_ANKLE: (60, 320), R_ANKLE: (-60 + leg, 320)})
    if hand_up or both_up:
        pts.update({R_ELBOW: (-100, -90), R_WRIST: (-110, -180)})
    if both_up or left_up:
        pts.update({L_ELBOW: (100, -90), L_WRIST: (110, -180)})
    low_vis: set[int] = set()        # 被手擋住、可信度低的點
    if hold == "wrist":
        pts.update({L_ELBOW: (40, 130), L_WRIST: (-80, 195)})
    elif hold == "right_shoulder":   # 手掌蓋在右肩上，手腕離肩膀約半個肩寬，右肩被擋住
        pts.update({L_ELBOW: (20, 90), L_WRIST: (-25, 45), L_INDEX: (-95, -5), L_PINKY: (-80, 15)})
        low_vis.add(R_SHOULDER)
    elif hold == "right_hip":        # 扠腰：手肘往外，手掌貼著腰側
        pts.update({R_ELBOW: (-160, 130), R_WRIST: (-115, 210), R_INDEX: (-75, 245), R_PINKY: (-85, 230)})
        low_vis.add(R_HIP)
    elif hold == "lap":              # 雙手放在腿上（手肘彎、貼近身體）：不該算扶腰
        pts.update({L_ELBOW: (85, 170), L_WRIST: (40, 215), L_INDEX: (25, 240), L_PINKY: (35, 238),
                    R_ELBOW: (-85, 170), R_WRIST: (-40, 215), R_INDEX: (-25, 240), R_PINKY: (-35, 238)})
    elif hold == "bent_side":        # 手肘微彎垂在身體旁邊：不該算扶腰
        pts.update({R_ELBOW: (-100, 110), R_WRIST: (-75, 200), R_INDEX: (-62, 238), R_PINKY: (-72, 236)})
    if wave:
        s = math.sin(2 * math.pi * 1.0 * t)
        sign = 1 if wave == "left" else -1
        w, e = (L_WRIST, L_ELBOW) if wave == "left" else (R_WRIST, R_ELBOW)
        pts[w] = (pts[w][0] + sign * 60 * s, pts[w][1])
        pts[e] = (pts[e][0] + sign * 30 * s, pts[e][1])
    out = {}
    for k, (x, y) in pts.items():
        if lying:                     # 轉 90 度：頭朝畫面左邊
            x, y = y, -x
        out[k] = Point(320 + x, 300 + y, 0.3 if k in low_vis else 0.95)
    return out


# ============================================================
# 模擬鏡頭的情境：假人在每一題會做什麼（purpose = 目前在問哪一題，t = 這題開始後幾秒）
# ============================================================
def _shake(t: float) -> float:
    return 0.3 * math.sin(2 * math.pi * 1.5 * t)


def _nod(t: float) -> float:
    return 0.2 * math.sin(2 * math.pi * 1.5 * t)


def _sim_ok(purpose: str, t: float):
    """站著、手腳都正常，搖頭不用打電話"""
    if purpose == "arms":
        return fake_pose(t, both_up=t > 0.5)
    if purpose == "legs":
        return fake_pose(t, leg=40 * math.sin(2 * math.pi * t))
    if purpose == "call_consent":
        return fake_pose(t, yaw=_shake(t))
    return fake_pose(t)


def _sim_hip(purpose: str, t: float):
    """坐在地上站不起來，右手一直扶著右腰；雙手舉得起來，腳動不了，點頭要打電話"""
    if purpose == "arms":
        return fake_pose(t, sitting=True, both_up=t > 0.5)
    if purpose == "call_consent":
        return fake_pose(t, sitting=True, hold="right_hip", pitch=_nod(t))
    return fake_pose(t, sitting=True, hold="right_hip")          # 動腳那題：腳沒動


def _sim_arm(purpose: str, t: float):
    """站著，左手一直握著右手腕；只舉得起左手，腳能動，搖頭不用打電話"""
    if purpose == "arms":
        return fake_pose(t, left_up=t > 0.5)
    if purpose == "legs":       # 握著手腕想一下，2.5 秒後才動腳
        return fake_pose(t, hold="wrist", leg=40 * math.sin(2 * math.pi * t) if t > 2.5 else 0.0)
    if purpose == "call_consent":
        return fake_pose(t, hold="wrist", yaw=_shake(t))
    return fake_pose(t, hold="wrist")


SIM_SCENARIOS = {
    "ok": {"pose": _sim_ok, "desc": "站著、手腳正常、搖頭"},
    "hip": {"pose": _sim_hip, "desc": "坐在地上站不起來、扶著右腰、腳動不了、點頭"},
    "arm": {"pose": _sim_arm, "desc": "握著右手腕、只舉得起左手、搖頭"},
}


def _blink_hand(pts: dict[int, Point], t: float) -> dict[int, Point]:
    """每 0.7 秒有 0.1 秒左手關鍵點看不清楚（模擬鏡頭抖動）"""
    if int(t * 10) % 7 == 0:
        for i in (L_WRIST, L_INDEX, L_PINKY):
            if i in pts:
                pts[i] = Point(pts[i].x, pts[i].y, 0.3)
    return pts


def run_demo():
    fps = 15
    dt = 1 / fps

    def simulate(duration: float, fn) -> GestureDetector:
        det = GestureDetector()
        t = 0.0
        while t < duration:
            det.update(fn(t), t)
            t += dt
        return det

    wave = lambda t, amp, hz=1.5: amp * math.sin(2 * math.pi * hz * t)
    cases = [
        ("搖頭（站著）", lambda t: fake_pose(t, yaw=wave(t, 0.3)), ["shake_head"]),
        ("點頭（站著）", lambda t: fake_pose(t, pitch=wave(t, 0.2)), ["nod"]),
        ("舉右手（站著）", lambda t: fake_pose(t, hand_up=t > 0.5), ["raise_hand"]),
        ("舉雙手（站著）", lambda t: fake_pose(t, both_up=t > 0.5), ["raise_hand", "raise_both"]),
        ("動腳（站著）", lambda t: fake_pose(t, leg=wave(t, 40, 1.0)), ["move_leg"]),
        ("搖頭（躺著）", lambda t: fake_pose(t, yaw=wave(t, 0.3), lying=True), ["shake_head"]),
        ("點頭（躺著）", lambda t: fake_pose(t, pitch=wave(t, 0.2), lying=True), ["nod"]),
        ("舉雙手（躺著）", lambda t: fake_pose(t, both_up=t > 0.5, lying=True), ["raise_hand", "raise_both"]),
        ("動腳（躺著）", lambda t: fake_pose(t, leg=wave(t, 40, 1.0), lying=True), ["move_leg"]),
        ("不動", lambda t: fake_pose(t), []),
        ("頭微微晃動（雜訊）", lambda t: fake_pose(t, yaw=0.03 * math.sin(7 * t), pitch=0.02 * math.cos(5 * t)), []),
        ("腳微微晃動（雜訊）", lambda t: fake_pose(t, leg=wave(t, 5, 3.0)), []),
        ("舉手一下就放下", lambda t: fake_pose(t, hand_up=0.5 < t < 0.8), []),
        ("看不到人", lambda t: None, []),
    ]
    passed = 0
    print("【動作辨識】")
    for name, fn, expected in cases:
        got = simulate(4.0, fn).detected
        ok = got == expected
        passed += ok
        print(f"{'✅' if ok else '❌'} {name:12} → 辨識：{got or '無'}（預期：{expected or '無'}）")

    # 每一題的答案：只看該題相關的動作
    question_cases = [
        ("雙手題：舉雙手", "arms", lambda t: fake_pose(t, both_up=t > 0.5), "both"),
        ("雙手題：只舉右手", "arms", lambda t: fake_pose(t, hand_up=t > 0.5), "right"),
        ("雙手題：沒舉手", "arms", lambda t: fake_pose(t), "none"),
        ("動腳題：有動", "legs", lambda t: fake_pose(t, leg=wave(t, 40, 1.0), lying=True), True),
        ("動腳題：沒動", "legs", lambda t: fake_pose(t, lying=True), False),
        ("打電話題：點頭", "call_consent", lambda t: fake_pose(t, pitch=wave(t, 0.2)), "nod"),
        ("打電話題：搖頭", "call_consent", lambda t: fake_pose(t, yaw=wave(t, 0.3)), "shake_head"),
        ("打電話題：只舉手", "call_consent", lambda t: fake_pose(t, hand_up=t > 0.5), ""),
    ]
    print("\n【每一題的答案】")
    for name, purpose, fn, expected in question_cases:
        got = simulate(4.0, fn).answer(purpose)
        ok = got == expected
        passed += ok
        print(f"{'✅' if ok else '❌'} {name:12} → {answer_text(purpose, got)}（預期：{answer_text(purpose, expected)}）")

    # 受傷觀察：觀察 6 秒
    def simulate_injury(fn, duration: float = 6.0) -> tuple[list[str], str]:
        inj = InjuryObserver()
        t = 0.0
        while t < duration:
            inj.update(fn(t), t)
            t += dt
        return inj.finish(), inj.main_posture()

    injury_cases = [
        ("站著不動", lambda t: fake_pose(t), []),
        ("坐在地上起不來", lambda t: fake_pose(t, sitting=True), ["cannot_stand"]),
        ("躺著起不來", lambda t: fake_pose(t, lying=True), ["cannot_stand"]),
        ("左手握著右手腕", lambda t: fake_pose(t, hold="wrist"), ["holding_wrist"]),
        ("左手扶著右肩（肩被擋住）", lambda t: fake_pose(t, hold="right_shoulder" if t > 0.5 else None),
         ["holding_right_shoulder"]),
        ("扶肩時手偶爾看不清楚", lambda t: _blink_hand(fake_pose(t, hold="right_shoulder" if t > 0.5 else None), t),
         ["holding_right_shoulder"]),
        ("坐地上＋右手扶腰", lambda t: fake_pose(t, sitting=True, hold="right_hip" if t > 0.5 else None),
         ["cannot_stand", "holding_right_hip"]),
        ("坐地上＋雙手放腿上", lambda t: fake_pose(t, sitting=True, hold="lap"), ["cannot_stand"]),
        ("手肘微彎垂在旁邊", lambda t: fake_pose(t, hold="bent_side"), []),
        ("扶肩只扶一下", lambda t: fake_pose(t, hold="right_shoulder" if 0.5 < t < 1.5 else None), []),
        ("只有右手在動（左手不動）", lambda t: fake_pose(t, wave="right"), ["left_arm_still"]),
        ("躺著＋只有左手在動", lambda t: fake_pose(t, wave="left", lying=True), ["cannot_stand", "right_arm_still"]),
        ("舉右手一次", lambda t: fake_pose(t, hand_up=t > 0.5), []),
        ("舉雙手（站著）", lambda t: fake_pose(t, both_up=t > 0.5), []),
        ("動腳（站著）", lambda t: fake_pose(t, leg=wave(t, 40, 1.0)), []),
        ("看不到人", lambda t: None, []),
    ]
    print("\n【疑似受傷觀察】")
    for name, fn, expected in injury_cases:
        got, posture = simulate_injury(fn)
        ok = got == expected
        passed += ok
        print(f"{'✅' if ok else '❌'} {name:14} → {got or '無'}  姿勢：{POSTURE_TEXT[posture]}"
              + ("" if ok else f"（預期：{expected or '無'}）"))

    total = len(cases) + len(question_cases) + len(injury_cases)
    print(f"\n通過 {passed}/{total}")
    return passed == total


# ============================================================
if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="C1 肢體反應確認（提問＋舉手／動腳／點頭／搖頭）")
    ap.add_argument("mode", nargs="?", default="demo", choices=["demo", "camera", "ask", "server"])
    ap.add_argument("--purpose", default="all", choices=QUESTION_ORDER + ["all"],
                    help="ask 模式要問哪一題：arms（舉雙手）、legs（動腳）、call_consent（要不要打電話）、all（三題，預設）")
    ap.add_argument("--event-id", help="三題問完，把結果送給 C2 時使用的事件編號")
    ap.add_argument("--source", default=CONFIG["SOURCE"], help="攝影機編號或影片／串流網址（預設 0）")
    ap.add_argument("--seconds", type=float, default=CONFIG["OBSERVE_SECONDS"], help="每題最多觀察秒數")
    ap.add_argument("--no-window", action="store_true", help="不顯示畫面")
    ap.add_argument("--no-voice", action="store_true", help="不用電腦語音唸問題，只顯示文字")
    args = ap.parse_args()
    CONFIG["SOURCE"] = args.source
    if args.no_voice:
        CONFIG["VOICE"] = False

    if args.mode == "demo":
        sys.exit(0 if run_demo() else 1)
    elif args.mode == "server":
        run_server(show=not args.no_window)
    elif args.mode == "ask":
        purposes = QUESTION_ORDER if args.purpose == "all" else [args.purpose]
        if args.event_id and args.purpose != "all":
            print("[C1] 只問一題時不會送給 C2；要送請用 --purpose all")
        run_check(args.source, args.seconds, show=not args.no_window, purposes=purposes,
                  event_id=args.event_id if args.purpose == "all" else None)
    else:
        print("[C1] 測試模式：對著鏡頭舉手／動腳／點頭／搖頭、坐下、扶著手腕或肩膀，按 q 結束")
        cam = PoseCamera(args.source)
        inj = InjuryObserver()
        try:
            observe(cam, None, show=not args.no_window, inj=inj)
        finally:
            cam.close()
            if not args.no_window:
                cam.cv2.destroyAllWindows()
        print("\n===== 觀察結果 =====")
        print_injury(inj.finish(), inj.main_posture())
