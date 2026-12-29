"""Zero-latency command vs gossip / side-conversation / media-dialogue intent gate."""

from __future__ import annotations

import re
from enum import StrEnum

from pulse.core.tier0 import Tier0Executor


class IntentVerdict(StrEnum):
    """Classification deciding whether Pulse executes or silently ignores an utterance."""

    COMMAND = "command"
    FOLLOWUP = "followup"
    AMBIENT_IGNORE = "ambient_ignore"


_WAKE_PREFIX_RE = re.compile(
    r"^\s*(?:(?:hey|ok|okay|hi|yo)\s+)?pulse\b[\s,.:;-]*",
    re.IGNORECASE,
)

# Clear assistant-directed command verbs & Hinglish PC commands.
_COMMAND_START_RE = re.compile(
    r"^(?:please\s+|can you\s+|could you\s+|would you\s+|just\s+|now\s+)?"
    r"(?:open|launch|start|close|minimize|maximize|restore|focus|switch|snap|hide|show|"
    r"search|find|google|look up|browse|go to|navigate|visit|"
    r"type|write|enter|press|click|tap|select|copy|paste|cut|undo|redo|save|delete|remove|"
    r"move|rename|create|make|read|summarize|translate|calculate|define|"
    r"play|pause|resume|stop|mute|unmute|volume|sound|brightness|dim|bright|turn|set|"
    r"increase|decrease|raise|lower|skip|forward|backward|rewind|seek|fullscreen|caption|"
    r"subtitle|next|previous|prev|refresh|reload|scroll|zoom|lock|unlock|sleep|restart|"
    r"shutdown|reboot|wifi|wi-fi|bluetooth|dark mode|light mode|"
    r"send|reply|message|msg|call|email|remind|remember|recall|forget|index|check|"
    r"what|what's|whats|who|who's|when|where|why|how|which|tell me|explain|list|take|"
    r"kholo|band karo|batao|chalao|chalaao|rok do|likho|dhoondo|dhundo)\b",
    re.IGNORECASE,
)

# Strong cues that someone is talking to a friend/family member rather than Pulse.
_GOSSIP_CUE_RE = re.compile(
    r"\b(?:bhai|bro|dude|yaar|arre|arey|mummy|mama|papa|dad|mom|didi|bhaiya|behen|"
    r"baby|honey|sweetie|mate|guys|everyone|everybody|listen bro|did you eat|"
    r"khana khaya|kahan hai|kaha hai|he said|she said|they said|they were|"
    r"i was telling|i told him|i told her|call me later|come here|sit down|"
    r"wait a minute|hold on bro|shut up|you know what|oh my god|haha|lol)\b",
    re.IGNORECASE,
)

# Narrative / third-person gossip snippets rarely directed at a PC assistant.
_NARRATIVE_START_RE = re.compile(
    r"^(?:yeah|yes yeah|no bro|actually|honestly|basically|so he|so she|so they|"
    r"and then|he told|she told|they told|i think he|i think she|i think they|"
    r"my friend|my mom|my dad|yesterday|last night|today morning)\b",
    re.IGNORECASE,
)

_FOLLOWUP_YES_NO_RE = re.compile(
    r"^(?:yes|yeah|yep|yup|no|nope|nah|ok|okay|sure|haan|ha|haanji|nahi|bilkul|"
    r"cancel|stop|done|that one|first|second|third|first one|second one|third one|"
    r"in brave|in chrome|in edge|in chat|new tab|another tab|this one|next one)\b",
    re.IGNORECASE,
)

_IGNORE_MARKER = "[IGNORE]"


def strip_ignore_marker(transcript: str) -> tuple[bool, str]:
    """Check if STT tagged the audio as ambient noise/gossip/media dialogue."""
    cleaned = transcript.strip()
    if not cleaned:
        return True, ""
    upper = cleaned.upper()
    if upper == _IGNORE_MARKER or upper.startswith(_IGNORE_MARKER):
        return True, ""
    return False, cleaned


def classify_utterance(
    text: str,
    *,
    in_followup_window: bool = False,
    media_playing: bool = False,
    wake_phrases: list[str] | None = None,
    tier0: Tier0Executor | None = None,
) -> IntentVerdict:
    """Decide in <1 ms whether spoken text is a command, follow-up, or gossip/ambient talk."""
    cleaned = text.strip()
    if not cleaned:
        return IntentVerdict.AMBIENT_IGNORE

    # 1. Explicitly addressed to Pulse -> always obey.
    if _WAKE_PREFIX_RE.match(cleaned):
        return IntentVerdict.COMMAND
    if wake_phrases:
        low = cleaned.lower()
        for wp in wake_phrases:
            p = wp.strip().lower()
            if p and (low == p or low.startswith(p + " ") or low.startswith(p + ",")):
                return IntentVerdict.COMMAND

    # 2. Check obvious gossip / side-talk cues directed at other people.
    has_gossip_cue = bool(_GOSSIP_CUE_RE.search(cleaned))
    matcher = tier0 or Tier0Executor()
    tier0_hit = matcher.match(cleaned) is not None

    # Allow unambiguous short Tier 0 commands unless clearly inside a gossip sentence.
    if tier0_hit and not (has_gossip_cue and len(cleaned.split()) > 3):
        return IntentVerdict.COMMAND

    # Reject clear multi-word gossip / third-person narrative when not addressed to Pulse.
    words = cleaned.split()
    if has_gossip_cue and not (
        in_followup_window and len(words) <= 3 and _FOLLOWUP_YES_NO_RE.match(cleaned)
    ):
        return IntentVerdict.AMBIENT_IGNORE

    if _NARRATIVE_START_RE.match(cleaned) and not in_followup_window:
        return IntentVerdict.AMBIENT_IGNORE

    # 3. Direct imperative / PC command / question.
    if _COMMAND_START_RE.match(cleaned):
        # During active media playback, ignore very long rambling movie dialog starting with
        # weak filler like "what..." unless it's short/crisp or asks a clear question.
        if media_playing and len(words) >= 14 and not cleaned.endswith("?"):
            return IntentVerdict.AMBIENT_IGNORE
        return IntentVerdict.COMMAND

    # 4. Short conversational follow-up right after Pulse spoke or acted.
    if in_followup_window and len(words) <= 10:
        return IntentVerdict.FOLLOWUP

    # 5. Everything else (especially stray lyrics/dialog while media plays) -> silently ignore.
    return IntentVerdict.AMBIENT_IGNORE
