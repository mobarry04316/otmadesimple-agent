"""
generate_tips.py

Uses the Claude API to generate a complete OT-tip slideshow:
a hook/title slide, several tip slides, and a caption + hashtags
for the TikTok post itself.

Keeping 3 posts a day from feeling samey:
  * FORMAT ROTATION (in code, not left to Claude's mood): every post is
    assigned a content format -- myth vs reality, scenario, checklist,
    relatable student moment, etc. -- cycling in a fixed order, so two
    posts in a row never share a structure.
  * HOOK OPENER: rotated so the hook isn't "OT students: here's how to..."
    every time.
  * RECENT-HISTORY AVOID LISTS: Claude is shown the last topics, hooks and
    caption endings and told not to echo them. Hooks/captions come from
    post_log.json, which is already committed to the repo after every
    successful post (each GitHub Actions run starts from a fresh checkout,
    so anything not committed would be forgotten).
  * PERFORMANCE FEEDBACK: if performance_summary.json exists, the best and
    worst recent posts are included as a weak hint about what lands.

Captions end with a question (comments were 0 across the first 41 posts),
use at most one emoji, and hashtags are de-duplicated in code.

Requires the ANTHROPIC_API_KEY environment variable.
"""

import os
import re
import json
import random
import datetime
import anthropic

try:
    from zoneinfo import ZoneInfo
    _ET = ZoneInfo("America/New_York")
except Exception:  # very old Python or missing tz database
    _ET = None

MODEL = "claude-sonnet-4-6"

HERE = os.path.dirname(__file__)
HISTORY_PATH = os.path.join(HERE, "topic_history.json")
POST_LOG_PATH = os.path.join(HERE, "post_log.json")
PERFORMANCE_SUMMARY_PATH = os.path.join(HERE, "performance_summary.json")

HISTORY_LIMIT = 90        # recent topics to remember (~30 days at 3 posts/day)
RECENT_HOOKS_SHOWN = 12   # recent hooks Claude is told not to echo
RECENT_CAPTIONS_SHOWN = 8
RECENT_OPENERS_AVOIDED = 3
MAX_ATTEMPTS = 3          # re-ask Claude if its answer breaks a rule
MAX_HASHTAGS = 8
MAX_CAPTION_EMOJI = 1

# Seed examples/inspiration -- Claude is asked to generate NEW topics in this
# spirit, not limited to this exact list. Kept small on purpose.
SEED_TOPICS = [
    "how to write a skilled documentation note in OT",
    "signs a client is ready to be discharged",
    "grading an activity up or down for OT treatment",
    "common ADL adaptive equipment and when to use it",
    "how to build rapport with a pediatric OT client",
    "clinical reasoning: choosing the right outcome measure",
    "energy conservation techniques for clients with fatigue",
    "sensory processing red flags to watch for",
    "splinting basics every new OT should know",
    "self-care tips for OT students to avoid burnout",
]

# One of these is assigned to every post. `how` tells Claude the structure.
FORMATS = [
    {"name": "myth vs reality",
     "how": "Open on a common myth or misconception about the topic. Slides: the myth, "
            "the reality, why it matters in real practice, what to do instead."},
    {"name": "mistake and fix",
     "how": "A mistake new OT students or new grads commonly make with the topic. Slides: "
            "the mistake, why it backfires, the fix, a short example of the fix in action."},
    {"name": "scenario",
     "how": "Drop the viewer into one realistic moment (a client refuses, a family member "
            "pushes back, a goal isn't working) and ask what they would do. Slides walk "
            "through the reasoning and a good answer."},
    {"name": "this vs that",
     "how": "Compare two related concepts, tools or approaches students mix up. Slides: "
            "what A is, what B is, the key difference, how to decide between them."},
    {"name": "checklist",
     "how": "3-4 specific things to look for or do. Each slide is exactly one item, "
            "concrete enough to use tomorrow."},
    {"name": "wish I knew",
     "how": "Honest peer-to-peer 'things I wish I knew before...' (fieldwork, a setting, "
            "NBCOT, your first caseload). Can be non-clinical: supervisors, time "
            "management, burnout. Warm and a little vulnerable."},
    {"name": "relatable moment",
     "how": "Light, relatable OT-student humor, like 'things OT students say vs what we "
            "actually mean' or a 'POV:' moment from fieldwork or class. Still clearly OT "
            "and still ends with something genuinely useful or reassuring."},
    {"name": "walkthrough",
     "how": "A step-by-step of doing one specific thing, in order. Each slide is one step."},
]

# Hook openers. None = no label prefix; open with a question that names a
# specific OT term or setting instead.
HOOK_OPENERS = ["OT students:", "OT tip:", "Fieldwork tip:", "New grad OT:", None]

# ---------------------------------------------------------------------------
# Daily e-book promo post
#
# One post a day (the first run of the day that comes AFTER at least one
# regular post, so the day's first post is always a plain tip) teaches a
# real tip tied to something inside the OT fieldwork guide sold on Etsy,
# then ends with a code-written "link in bio" slide. The product's full
# name and its price are never shown on a slide or in a caption -- the
# code scrubs both even if Claude slips. Set the repo variable
# PROMO_POSTS to "false" to switch promo posts off.
# ---------------------------------------------------------------------------

PROMO_ENABLED = os.environ.get("PROMO_POSTS", "true").lower() != "false"

# The only facts Claude may use about the guide (from the Etsy listing).
PROMO_FACTS = (
    "made by an OT student for other OT students; helps you feel prepared for your first "
    "day of fieldwork; covers 7 settings (skilled nursing, school-based, acute care, hand "
    "therapy, inpatient psychiatry, pediatrics, outpatient neurology); includes an overview "
    "of each setting, intervention idea banks, 14 clinical reasoning case studies with "
    "guided prompts, Level I and Level II reflection journal templates, a terminology and "
    "acronym sheet, and a fieldwork survival checklist; one digital PDF, 47 pages, usable on "
    "a phone, tablet or laptop"
)

# Each angle = a topic Claude teaches + two matching call-to-action slides.
PROMO_ANGLES = [
    {"name": "skilled nursing first day",
     "topic": "what to expect and how to prepare for your first day of fieldwork in skilled nursing",
     "cta": ["the skilled nursing overview is in my fieldwork kit, link in bio",
             "want the full setting overviews? fieldwork kit is in my bio"]},
    {"name": "school-based first day",
     "topic": "what to expect and how to prepare for fieldwork in a school-based setting",
     "cta": ["the school-based overview is in my fieldwork kit, link in bio",
             "all 7 settings are covered in my fieldwork kit, link in bio"]},
    {"name": "acute care first day",
     "topic": "what to expect and how to prepare for your first day of fieldwork in acute care",
     "cta": ["the acute care overview is in my fieldwork kit, link in bio",
             "want the full setting overviews? fieldwork kit is in my bio"]},
    {"name": "hand therapy first day",
     "topic": "what to expect and how to prepare for fieldwork in hand therapy",
     "cta": ["the hand therapy overview is in my fieldwork kit, link in bio",
             "all 7 settings are covered in my fieldwork kit, link in bio"]},
    {"name": "inpatient psych first day",
     "topic": "what to expect and how to prepare for fieldwork in inpatient psychiatry",
     "cta": ["the inpatient psych overview is in my fieldwork kit, link in bio",
             "want the full setting overviews? fieldwork kit is in my bio"]},
    {"name": "pediatrics first day",
     "topic": "what to expect and how to prepare for fieldwork in pediatrics",
     "cta": ["the pediatrics overview is in my fieldwork kit, link in bio",
             "all 7 settings are covered in my fieldwork kit, link in bio"]},
    {"name": "outpatient neuro first day",
     "topic": "what to expect and how to prepare for fieldwork in outpatient neurology",
     "cta": ["the outpatient neuro overview is in my fieldwork kit, link in bio",
             "want the full setting overviews? fieldwork kit is in my bio"]},
    {"name": "clinical reasoning case study",
     "topic": "a short clinical reasoning mini case study: a scenario, then the questions an OT "
              "should ask themselves, then how to reason through it",
     "cta": ["14 case studies with guided prompts are in my fieldwork kit, link in bio",
             "practice more cases like this with my fieldwork kit, link in bio"]},
    {"name": "reflection journaling",
     "topic": "how to reflect on fieldwork (Level I or Level II) so you actually learn from "
              "each day instead of just surviving it",
     "cta": ["Level I and II reflection templates are in my fieldwork kit, link in bio",
             "my fieldwork kit has journal templates for this, link in bio"]},
    {"name": "acronyms and terminology",
     "topic": "common abbreviations and terminology a student hears on day one of fieldwork "
              "and what they actually mean in practice",
     "cta": ["the full acronym sheet is in my fieldwork kit, link in bio",
             "my fieldwork kit has the whole terminology sheet, link in bio"]},
    {"name": "first-week checklist",
     "topic": "a practical checklist for surviving your first week of fieldwork",
     "cta": ["the full fieldwork checklist is in my fieldwork kit, link in bio",
             "made by an OT student, for OT students. fieldwork kit in my bio"]},
    {"name": "intervention ideas",
     "topic": "how to come up with intervention ideas on the spot when your supervisor asks "
              "'what would you do?'",
     "cta": ["intervention idea banks are in my fieldwork kit, link in bio",
             "made by an OT student, for OT students. fieldwork kit in my bio"]},
]

# Never allowed on a slide or in a caption.
_PRICE_PATTERN = re.compile(r"\$\s?\d[\d,]*(?:\.\d+)?|\b\d+(?:\.\d+)?\s?(?:dollars|usd)\b", re.IGNORECASE)
_FULL_NAME_PATTERN = re.compile(r"\b(?:ot\s+)?fieldwork\s+survival\s+kit\b|\bsurvival\s+kit\b", re.IGNORECASE)

PROMO_BRIEF = """PROMO POST. This slideshow gently promotes a digital fieldwork guide that the \
page's owner (an OT student) made for other OT students. It is still a real, useful tip \
post first.

ANGLE (what to teach): {topic}

Rules for this promo post -- these override the 4-6 slide rule above:
- Write ONLY the tip slides: the hook plus 2-3 tip slides, so 3-4 slides in total. The \
promo slide and the follow slide are added automatically afterward.
- Do NOT mention the guide, a kit, a link, a shop, a price or any buying language inside \
the slides. The slides just teach.
- Teach something concrete the viewer can use, in the page's usual casual voice.
- Caption: 1-2 sentences. Include one natural mention that the fieldwork kit is in your \
bio (say "link in bio"), and end with ONE genuine question about the topic that invites \
comments. Never write the product's full name, never mention a price or a discount.
- Include #otfieldwork or #fieldwork among the hashtags.
- Facts about the guide you may use, and nothing beyond these: {facts}."""

SYSTEM_PROMPT = """You write short, punchy educational slideshow scripts for an \
occupational therapy TikTok page (@otmadesimple) aimed at OT students and \
new clinicians. Tone: warm, encouraging, peer-to-peer -- like a fellow \
student sharing a tip, not a textbook. Lowercase, casual phrasing is fine \
and matches the page's existing style.

Each slide's text must be SHORT -- one sentence or a fragment, similar in \
length to:
  "start with what the pt did, not what you did"
  "documentation is a skill and it takes time like everything else"

HOOK (first slide): must make it obvious at a glance this is an OT post \
and promise something specific. Keep it under about 14 words -- long hooks \
force the text to shrink. It must either start with a label like "OT \
students:" or "OT tip:", or name a specific OT term (fieldwork, ADLs, \
clinical reasoning, NBCOT, goals, documentation...). Avoid generic \
self-help phrasing that could belong to any niche. You'll be told which \
opener to use this time and which hooks to avoid echoing.

PLAIN TEXT ONLY: the "slides" strings must contain no emoji anywhere. The \
single hook emoji goes ONLY in the separate "hook_emoji" field.

TOPIC: pick a specific, concrete topic. You'll be given recent topics -- \
don't repeat or closely overlap them. Also notice which practice areas are \
over-represented in that list and choose from an under-represented one: \
pediatrics, mental health, older adults / skilled nursing, hand therapy, \
acute care, school-based practice, home health, low vision, neuro rehab, \
documentation and billing, assessments, adaptive equipment, fieldwork and \
student life, NBCOT prep, burnout and boundaries. Don't begin every topic \
with "how to use" -- the assigned format decides the angle.

CAPTION: 1-2 sentences in the same casual voice. The final sentence must be \
ONE genuine question that invites OT students or clinicians to answer in \
the comments, specific to this post's topic and answerable in a sentence \
(good: "what's the cue you catch yourself overusing?" -- bad: "thoughts?"). \
Use at most one emoji in the whole caption. A "save this" nudge is optional \
and must not be worded like the recent caption endings you'll be shown.

HASHTAGS: 4-8, lowercase, no duplicates, mixing 2 broad (#occupationaltherapy, \
#otstudent) with specific ones for the topic.

Example topic style (inspiration only):
""" + "\n".join(f"- {t}" for t in SEED_TOPICS) + """

Respond with ONLY valid JSON, no markdown fences, in this exact shape:
{
  "topic": "<the specific topic you chose>",
  "hook_emoji": "<single emoji that fits the topic>",
  "slides": ["<hook slide text>", "<slide 2>", "<slide 3>", ...],
  "caption": "<caption ending in a question>",
  "hashtags": ["#tag1", "#tag2", ...]
}

Generate between 4 and 6 slides total including the hook -- a follow/CTA \
slide with the account handle is appended automatically afterward, so do \
NOT write one yourself."""


# ---------------------------------------------------------------------------
# History / log helpers
# ---------------------------------------------------------------------------

def _load_json(path, default):
    if not os.path.exists(path):
        return default
    try:
        with open(path) as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return default


def _load_history():
    history = _load_json(HISTORY_PATH, [])
    return history if isinstance(history, list) else []


def _save_history(history):
    with open(HISTORY_PATH, "w") as f:
        json.dump(history[-HISTORY_LIMIT:], f, indent=2)


def _load_post_log():
    log = _load_json(POST_LOG_PATH, [])
    return log if isinstance(log, list) else []


def _load_performance_summary():
    summary = _load_json(PERFORMANCE_SUMMARY_PATH, None)
    return summary if isinstance(summary, dict) else None


def _caption_ending(caption):
    """Last sentence of the caption body (ignoring the hashtag block)."""
    body = (caption or "").split("\n\n")[0].strip()
    if not body:
        return ""
    return re.split(r"(?<=[.!?])\s+", body)[-1]


def _pick_format(post_count):
    # Stride 3 is coprime with 8 formats, so consecutive posts always differ
    # and the order doesn't look like a simple loop.
    return FORMATS[(post_count * 3) % len(FORMATS)]


def _et_date(naive_utc):
    """The calendar date (US Eastern) of a naive-UTC datetime."""
    aware = naive_utc.replace(tzinfo=datetime.timezone.utc)
    if _ET:
        return aware.astimezone(_ET).date()
    return (naive_utc - datetime.timedelta(hours=5)).date()


def _is_promo_slot(post_log, now=None):
    """
    True when this run should be the day's e-book promo: at least one regular
    post has already gone out today (US Eastern) and no promo yet today.
    Based on the log rather than the clock because GitHub's scheduled runs
    can start hours late, so a fixed time slot isn't reliable.
    """
    if not PROMO_ENABLED:
        return False
    now = now or datetime.datetime.utcnow()
    today = _et_date(now)
    todays = []
    for entry in post_log:
        try:
            posted = datetime.datetime.fromisoformat(entry["posted_at"].rstrip("Z"))
        except (KeyError, ValueError, AttributeError):
            continue
        if _et_date(posted) == today:
            todays.append(entry)
    return len(todays) >= 1 and not any(e.get("promo") for e in todays)


def _pick_promo_angle(post_log):
    used = sum(1 for e in post_log if e.get("promo"))
    return PROMO_ANGLES[used % len(PROMO_ANGLES)]


def _scrub(text):
    """Remove prices and the product's full name, whatever Claude wrote."""
    text = _PRICE_PATTERN.sub("", text)
    text = _FULL_NAME_PATTERN.sub("fieldwork kit", text)
    return re.sub(r"[ \t]{2,}", " ", text).strip()


def _pick_opener(recent_hooks):
    """Random opener, skipping any used by the last few hooks."""
    recent = [h.lower() for h in recent_hooks[-RECENT_OPENERS_AVOIDED:]]
    candidates = [
        o for o in HOOK_OPENERS
        if o is None or not any(h.startswith(o.lower()) for h in recent)
    ]
    return random.choice(candidates or HOOK_OPENERS)


# ---------------------------------------------------------------------------
# Output validation / cleanup
# ---------------------------------------------------------------------------

_EMOJI_BASE = (
    "[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF"
    "\U00002190-\U000021FF\U00002300-\U000023FF]"
)
# One emoji = a base symbol plus any variation selectors / ZWJ-joined parts,
# so "👩‍⚕️" counts once and "🧠✨" counts twice.
_EMOJI_PATTERN = re.compile(
    _EMOJI_BASE + "[\U0000FE0F\U0001F3FB-\U0001F3FF]*"
    "(?:\U0000200D" + _EMOJI_BASE + "[\U0000FE0F\U0001F3FB-\U0001F3FF]*)*"
)

_OT_SIGNAL = re.compile(
    r"\bOT\b|\bOTA\b|\bOTD\b|\bOTR\b|occupational|fieldwork|\bADLs?\b|NBCOT|clinical reasoning",
    flags=re.IGNORECASE,
)


def _limit_emoji(text, max_count):
    """Keep the first `max_count` emoji in `text`, drop the rest."""
    seen = 0

    def _sub(match):
        nonlocal seen
        seen += 1
        return match.group(0) if seen <= max_count else ""

    out = _EMOJI_PATTERN.sub(_sub, text)
    return re.sub(r"[ \t]{2,}", " ", out).strip()


def _clean_hashtags(tags):
    cleaned, seen = [], set()
    for tag in tags:
        tag = re.sub(r"\s+", "", str(tag)).lower()
        tag = "#" + tag.lstrip("#")
        if len(tag) > 1 and tag not in seen:
            seen.add(tag)
            cleaned.append(tag)
    return cleaned[:MAX_HASHTAGS]


def _extract_json(raw):
    """Pull the JSON object out of the reply even if wrapped in fences/prose."""
    start, end = raw.find("{"), raw.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("no JSON object found in reply")
    return json.loads(raw[start:end + 1])


def _problems(result, promo=False):
    """Rule violations worth asking Claude to fix (empty list = good)."""
    problems = []
    if not isinstance(result, dict):
        return ["reply was not a JSON object"]
    for key in ("topic", "hook_emoji", "slides", "caption", "hashtags"):
        if key not in result:
            problems.append(f'missing the "{key}" field')
    if problems:
        return problems

    low, high = (3, 4) if promo else (4, 6)
    slides = result["slides"]
    if not (isinstance(slides, list) and low <= len(slides) <= high
            and all(isinstance(s, str) and s.strip() for s in slides)):
        problems.append(f'"slides" must be {low}-{high} non-empty strings')
    elif not _OT_SIGNAL.search(slides[0]):
        problems.append("the hook slide doesn't clearly signal OT -- name OT or a specific OT term")

    if "?" not in str(result["caption"]):
        problems.append("the caption must end with a question")
    if promo and "bio" not in str(result["caption"]).lower():
        problems.append('the caption must mention that the fieldwork kit is in your bio ("link in bio")')

    everything = " ".join([str(result["caption"])] + [str(s) for s in slides if isinstance(s, str)]) \
        if isinstance(slides, list) else str(result["caption"])
    if _PRICE_PATTERN.search(everything):
        problems.append("remove any price or dollar amount from the slides and caption")
    if _FULL_NAME_PATTERN.search(everything):
        problems.append('never write the product\'s full name; say "fieldwork kit" if you must refer to it')
    if not isinstance(result["hashtags"], list) or not result["hashtags"]:
        problems.append('"hashtags" must be a non-empty list')
    return problems


def _fatal(result):
    """Problems we can't post through (vs. soft ones we can accept)."""
    if not isinstance(result, dict):
        return True
    if not all(k in result for k in ("topic", "hook_emoji", "slides", "caption", "hashtags")):
        return True
    slides = result["slides"]
    return not (isinstance(slides, list) and len(slides) >= 2
                and all(isinstance(s, str) and s.strip() for s in slides)
                and isinstance(result["hashtags"], list))


def _clean(result, fmt, promo_angle=None):
    result["slides"] = [_scrub(s) for s in result["slides"]]
    caption = _scrub(str(result["caption"]))
    result["hashtags"] = _clean_hashtags(result["hashtags"])
    result["hook_emoji"] = str(result["hook_emoji"]).strip()

    if promo_angle:
        if "bio" not in caption.lower():  # last-resort guarantee of the CTA
            caption = "the fieldwork kit is linked in my bio. " + caption
        # Code writes the promo slide so its wording is always on-message,
        # accurate, and free of the full product name and any price.
        result["slides"].append(random.choice(promo_angle["cta"]))
        result["promo"] = True
        result["format"] = "promo: " + promo_angle["name"]
    else:
        result["promo"] = False
        result["format"] = fmt["name"]

    result["caption"] = _limit_emoji(caption, MAX_CAPTION_EMOJI)
    return result


# ---------------------------------------------------------------------------
# Prompt assembly + generation
# ---------------------------------------------------------------------------

def _build_user_content(history, post_log, performance, fmt, opener, promo_angle=None):
    parts = []

    if promo_angle:
        parts.append(PROMO_BRIEF.format(topic=promo_angle["topic"], facts=PROMO_FACTS))
    else:
        parts.append(
            f"FORMAT for this post: {fmt['name']}\n{fmt['how']}"
        )

    if opener:
        parts.append(f'HOOK OPENER for this post: start the hook with "{opener}"')
    else:
        parts.append(
            "HOOK OPENER for this post: no label prefix. Open the hook with a question "
            "that names a specific OT term or setting."
        )

    parts.append(
        "Recently used topics (don't repeat or overlap these):\n"
        + ("\n".join(f"- {t}" for t in history) if history else "(none yet)")
    )

    recent_hooks = [e["hook"] for e in post_log[-RECENT_HOOKS_SHOWN:] if e.get("hook")]
    if recent_hooks:
        parts.append(
            "Recent hooks (don't reuse their opening words or sentence pattern -- in "
            "particular don't lean on \"here's how to...\" again):\n"
            + "\n".join(f"- {h}" for h in recent_hooks)
        )

    endings = [
        _caption_ending(e.get("caption"))
        for e in post_log[-RECENT_CAPTIONS_SHOWN:]
    ]
    endings = [x for x in endings if x]
    if endings:
        parts.append(
            "Recent caption endings (word yours differently):\n"
            + "\n".join(f"- {x}" for x in endings)
        )

    if performance and performance.get("top_performers"):
        lines = [
            "Real performance data from past posts. The sample is small, so treat this as a "
            "weak hint about which angles resonate with this audience, not a rule -- and "
            "don't copy these topics (they're already in the avoid list).",
            "",
            "Best performers:",
        ]
        for p in performance["top_performers"]:
            stats = f" -- {p['stats']}" if p.get("stats") else ""
            lines.append(f"- \"{p['hook']}\" (topic: {p['topic']}){stats}")
        if performance.get("underperformers"):
            lines += ["", "Weakest performers:"]
            for p in performance["underperformers"]:
                stats = f" -- {p['stats']}" if p.get("stats") else ""
                lines.append(f"- \"{p['hook']}\" (topic: {p['topic']}){stats}")
        parts.append("\n".join(lines))

    return "\n\n".join(parts)


def generate_tip_set(client=None, promo=None):
    """
    Generate one slideshow's worth of content, with a rotating format and
    hook opener, steered away from recent topics/hooks/caption endings and
    informed by past performance. Re-asks Claude (up to MAX_ATTEMPTS) if the
    reply breaks a rule; accepts a soft miss on the last attempt rather than
    failing the whole run.

    promo=None decides automatically (one e-book promo post per day, see
    _is_promo_slot); pass True/False to force it, e.g. for testing.
    """
    client = client or anthropic.Anthropic()
    history = _load_history()
    post_log = _load_post_log()
    performance = _load_performance_summary()

    if promo is None:
        promo = _is_promo_slot(post_log)
    promo_angle = _pick_promo_angle(post_log) if promo else None

    post_count = len(post_log) if post_log else len(history)
    fmt = _pick_format(post_count)
    opener = _pick_opener([e.get("hook", "") for e in post_log])

    user_content = _build_user_content(history, post_log, performance, fmt, opener, promo_angle)

    result = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        message = client.messages.create(
            model=MODEL,
            max_tokens=1000,
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": user_content}],
        )
        raw = message.content[0].text.strip()

        try:
            result = _extract_json(raw)
            problems = _problems(result, promo=bool(promo_angle))
        except (ValueError, json.JSONDecodeError) as e:
            result, problems = None, [f"reply wasn't valid JSON ({e})"]

        if not problems:
            break

        print(f"Attempt {attempt}/{MAX_ATTEMPTS}: {'; '.join(problems)}")
        if attempt < MAX_ATTEMPTS:
            user_content += (
                "\n\nYour previous reply had these problems -- fix them and reply "
                "again with the full JSON:\n" + "\n".join(f"- {p}" for p in problems)
            )

    if result is None or _fatal(result):
        raise RuntimeError(f"Claude never returned usable content after {MAX_ATTEMPTS} attempts")

    result = _clean(result, fmt, promo_angle)

    history.append(result["topic"])
    _save_history(history)

    return result


if __name__ == "__main__":
    import sys
    force = True if "promo" in sys.argv[1:] else (False if "regular" in sys.argv[1:] else None)
    print(json.dumps(generate_tip_set(promo=force), indent=2))
