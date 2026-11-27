"""
FRIDAY - crisis.py
Crisis-language detection for typed and spoken queries (the phone has the same pattern
in LocalRules.kt — keep them identical).
"""
import re

# Phrases about self-harm / not wanting to live. Bare "no point" is excluded on
# purpose: "there's no point in this meeting" must not trigger a helpline message.
# shortcut: keyword matching misses indirect phrasing; upgrade to a reviewed classifier before real users.
_CRISIS_PATTERNS = re.compile(
    r"\b(can'?t go on|don'?t want to (be here|live|be alive|wake up)|"
    r"want to die|wanna die|wish i (was|were) dead|better off (dead|without me)|"
    r"kill(ing)? my ?self|end (it all|my life)|take my (own )?life|"
    r"suicid\w*|self[- ]?harm\w*|hurt(ing)? my ?self|cut(ting)? my ?self|"
    r"no (point|reason) (in |to )?(living|being alive|going on|carrying on|anymore))\b",
    re.IGNORECASE,
)

# Tele-MANAS: Government of India mental-health line, free and meant to be 24/7.
CRISIS_MESSAGE = (
    "It sounds like you're going through something really painful, and you don't have to face it alone. "
    "Please call Tele-MANAS at 14416 (free, 24/7) or 112 if you're in immediate danger."
)


def detect_crisis(text: str) -> bool:
    """Shared check used for typed text and voice transcripts."""
    return bool(text) and bool(_CRISIS_PATTERNS.search(text))
