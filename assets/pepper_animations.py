# -*- coding: utf-8 -*-
"""Approved NAOqi 2.5 animation variants; Python 2.7 compatible.

Verify each path and physical movement on the target Pepper before public use.
"""

ANIMATIONS = {
    "dance":(
        "dance_moves/headbang_dance",
        "dance_moves/guitar_dance",
        "dance_moves/epic_sax_guy",
        "ddss-test-gestures/Stand/Gestures/Macarena"
    ),
    "listening_nod": (
        "ddss-test-gestures/listening_nod",
    ),
    "epic_sax_dance": (
        "ddss-test-gestures/epic_sax_dance",
    ),
    "macarena": (
        "ddss-test-gestures/Stand/Gestures/Macarena",
    ),
    "wave": (
        "animations/Stand/Gestures/Hey_1",
        "animations/Stand/Gestures/Hey_3",
        "animations/Stand/Gestures/Hey_4",
    ),
    "nod": (
        "animations/Stand/Gestures/Yes_1",
        "animations/Stand/Gestures/Yes_2",
        "animations/Stand/Gestures/Yes_3",
    ),
    "think": (
        "animations/Stand/Gestures/Thinking_1",
        "animations/Stand/Gestures/Thinking_3",
        "animations/Stand/Gestures/Thinking_4",
    ),
    "explain": (
        "animations/Stand/Gestures/Explain_1",
        "animations/Stand/Gestures/Explain_2",
        "animations/Stand/Gestures/Explain_3",
        "animations/Stand/Gestures/Explain_4",
    ),
    "emphasize": (
        "animations/Stand/Gestures/YouKnowWhat_1",
        "animations/Stand/Gestures/YouKnowWhat_2",
        "animations/Stand/Gestures/YouKnowWhat_3",
    ),
    "present_choice": ("animations/Stand/Gestures/Choice_1",),
    "contrast": ("animations/Stand/Gestures/But_1",),
    "summarize": (
        "animations/Stand/Gestures/Everything_1",
        "animations/Stand/Gestures/Everything_2",
    ),
    "uncertain": (
        "animations/Stand/Gestures/IDontKnow_1",
        "animations/Stand/Gestures/IDontKnow_2",
    ),
    "disagree": (
        "animations/Stand/Gestures/No_1",
        "animations/Stand/Gestures/No_2",
    ),
    "celebrate": (
        "animations/Stand/Emotions/Positive/Happy_4",
        "animations/Stand/Gestures/Enthusiastic_4",
    ),
    "calm": (
        "animations/Stand/Emotions/Positive/Peaceful_1",
        "animations/Stand/Gestures/CalmDown_1",
    ),
    "invite": (
        "animations/Stand/Gestures/Please_1",
        "animations/Stand/Gestures/Give_3",
    ),
    "refer_to_visitor": (
        "animations/Stand/Gestures/You_1",
        "animations/Stand/Gestures/You_4",
    ),
    "show_tablet": ("animations/Stand/Gestures/ShowTablet_3",),
    "indicate_above": (
        "animations/Stand/Gestures/ShowSky_1",
        "animations/Stand/Gestures/ShowSky_2",
    ),
    "indicate_below": (
        "animations/Stand/Gestures/ShowFloor_1",
        "animations/Stand/Gestures/ShowFloor_3",
    ),
    # Kiosk standby movement-only actions (swap with custom Choregraphe paths anytime).
    "kiosk_greet": (
        "animations/Stand/Gestures/Hey_1",
        "animations/Stand/Gestures/Hey_3",
        "animations/Stand/Gestures/Hey_4",
    ),
    "kiosk_introduce": (
        "animations/Stand/Gestures/Please_1",
        "animations/Stand/Gestures/Explain_1",
        "animations/Stand/Gestures/Give_3",
    ),
    "kiosk_dismiss": (
        "animations/Stand/Gestures/Hey_1",
        "animations/Stand/Emotions/Positive/Peaceful_1",
    ),
}
