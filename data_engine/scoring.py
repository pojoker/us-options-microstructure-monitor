"""Stress score and regime rules from reference/original_dashboard.html."""
import math

INDICATORS = (
    "vixeqVix", "dspx", "nvda", "vix", "vvix", "vixVxv", "vix9dVix", "skew",
    "pcEquity", "pcTotal", "pcIndex", "spxGex", "dealerGamma", "dixPct",
)
STRESS_INPUTS = set(INDICATORS) - {"skew", "dspx", "nvda"}


def clamp(value, low, high):
    return min(max(value, low), high)


def compute_stress_index(s):
    if any(s.get(key) is None for key in STRESS_INPUTS):
        return None
    total = (
        clamp((s["vix"] - 14) / (36 - 14) * 15, 0, 15)
        + clamp((s["vvix"] - 85) / (135 - 85) * 10, 0, 10)
        + clamp((s["vixVxv"] - .88) / (1.12 - .88) * 9, 0, 9)
        + clamp((s["vix9dVix"] - .88) / (1.12 - .88) * 6, 0, 6)
        + clamp((20 - s["spxGex"]) / 140 * 12, 0, 12)
        + clamp((1 - s["dealerGamma"]) / 10 * 10, 0, 10)
        + clamp((45.5 - s["dixPct"]) / (45.5 - 38.5) * 8, 0, 8)
        + clamp((2.5 - s["vixeqVix"]) / (2.5 - 1.35) * 15, 0, 15)
        + clamp((s["pcEquity"] - .50) / (.90 - .50) * 6, 0, 6)
        + clamp((s["pcTotal"] - .80) / (1.35 - .80) * 5, 0, 5)
        + clamp((s["pcIndex"] - 1) / (1.40 - 1) * 4, 0, 4)
    )
    return math.floor(clamp(total, 0, 100) + .5)


def detect_regime(s):
    if any(s.get(key) is None for key in STRESS_INPUTS | {"skew"}):
        return None
    macro = (s["pcIndex"] >= 1.25 and s["pcEquity"] >= .80) or s["dealerGamma"] <= -8.6
    if ((s["vix"] >= 26 and (s["vixVxv"] >= 1 or s["vvix"] >= 110))
            or (s["dealerGamma"] <= -4.5 and s["spxGex"] <= -50)):
        return {"stage": 3, "color": "red", "macroDefense": macro,
                "title": ("阶段三升级：Vanna 踩踏与宏观全面防御" if macro
                          else "阶段三：负反馈翻转与 Vanna 踩踏加速期")}
    if s["dealerGamma"] >= 1.5 and s["spxGex"] >= 25 and s["vix"] < 18 and s["skew"] < 158:
        return {"stage": 1, "title": "阶段一：缩圈与离散稳态期", "color": "green", "macroDefense": False}
    if (s["vixVxv"] < 1 and s["vvix"] < 110 and s["skew"] < 155
            and s["dixPct"] >= 43.5 and s["spxGex"] < 25 and s["vixeqVix"] < 2):
        return {"stage": 4, "title": "阶段四：极端出清与反向 Vanna 修复期", "color": "blue", "macroDefense": False}
    return {"stage": 2, "title": "阶段二：拥挤见顶与先遣撤退期", "color": "amber", "macroDefense": False}


def assess(record):
    values = record["values"]
    record["stress_score"] = compute_stress_index(values)
    record["regime"] = detect_regime(values)
    return record
