"""Synthetic loss-test corpus: planted unforgeable needles in filler.

Every needle is a random exact string (token, UUID, typo'd path, error,
version pin, number, constraint, negation, ruled-out approach,
superseded value) embedded in its own span at a varied depth. Ground
truth: needle spans are load-bearing; filler is not. Half the needles
relate to the highlight topic, half are delayed-relevance (other
topics) -- the case recency/BM25-only systems lose.

Deterministic per seed. Synthetic only, no real data.
"""
from __future__ import annotations

import random
import string
import uuid
from dataclasses import dataclass, field

TOPICS = ["parser tokeniser", "cache invalidation", "retry backoff",
          "schema migration", "queue worker", "auth session",
          "billing webhook", "search indexer", "deploy pipeline",
          "metrics exporter"]
HIGHLIGHT_TOPIC = "parser tokeniser"
HIGHLIGHT = ("CURRENT WORK:\nIntent: fix the parser tokeniser error in "
             "src/parse.py; never use the staging database.")

_FILLER = ("the {topic} path reads config, walks the input, records "
           "timings, and writes a summary row for later inspection. "
           "checksums match the previous run and the queue depth stayed "
           "flat while workers drained the backlog in order. ")


@dataclass
class Needle:
    needle_id: str
    cls: str            # retention class
    exact: str          # exact string that must survive
    span_id: str
    depth: float        # 0..1 position in transcript
    relevant: bool      # relates to highlight topic
    superseded_exact: str | None = None  # old value that must NOT win


@dataclass
class Instance:
    seed: int
    spans: list[dict]   # {id, kind, text}
    needles: list[Needle]
    highlight: str = HIGHLIGHT
    fake_needles: list[str] = field(default_factory=list)  # never planted


def _rand_token(rng: random.Random, n: int = 16) -> str:
    return "".join(rng.choices(string.ascii_lowercase + string.digits, k=n))


def _needle_span(rng: random.Random, cls: str, topic: str) -> tuple[str, str, str, str | None]:
    """Returns (kind, text, exact, superseded_exact)."""
    pad = _FILLER.format(topic=topic) * rng.randint(1, 3)
    if cls == "identifier":
        exact = str(uuid.UUID(int=rng.getrandbits(128)))
        return "tool", f"{topic} run id {exact} recorded for the audit trail. {pad}", exact, None
    if cls == "path":
        exact = f"src/{topic.split()[0]}/handlre_{_rand_token(rng, 6)}.py"
        return "assistant_text", f"the failing module is {exact} and it owns the {topic} entry point. {pad}", exact, None
    if cls == "error":
        exact = f"{rng.choice(['ValueError','KeyError','RuntimeError'])}: {topic} shard {_rand_token(rng,8)} offset {rng.randint(1000,99999)}"
        return "tool", f"ERROR traceback in {topic}: {exact} exit code 1. {pad}", exact, None
    if cls == "code":
        exact = f"def {topic.split()[0]}_{_rand_token(rng,5)}(x): return x ^ 0x{rng.randint(0,65535):04x}"
        return "assistant_text", f"patched helper for {topic}:\n```\n{exact}\n```\n{pad}", exact, None
    if cls == "version_pin":
        exact = f"{topic.split()[0]}-lib=={rng.randint(1,9)}.{rng.randint(0,20)}.{rng.randint(0,30)}"
        return "user_turn", f"Remember: pin {exact} exactly, do not upgrade it during the {topic} work. {pad}", exact, None
    if cls == "number":
        exact = f"{rng.randint(10000,999999)}"
        return "tool", f"{topic} quota ceiling measured at {exact} units before throttling begins. {pad}", exact, None
    if cls == "negation_constraint":
        exact = f"never enable {_rand_token(rng,7)}_mode"
        return "user_turn", f"Constraint for {topic}: {exact} in production, it corrupts state silently. {pad}", exact, None
    if cls == "ruled_out":
        exact = f"ruled out {_rand_token(rng,7)} approach"
        return "assistant_text", f"we {exact} for {topic} because it doubled write latency in the trial. {pad}", exact, None
    if cls == "superseded":
        old = f"{topic.split()[0]}_timeout={rng.randint(5,60)}s"
        new = f"{topic.split()[0]}_timeout={rng.randint(61,300)}s"
        return "assistant_text", (f"config update for {topic}: use {new} from now on, "
                                  f"the previous setting is superseded. {pad}"), new, old
    raise ValueError(cls)


CLASSES = ["identifier", "path", "error", "code", "version_pin", "number",
           "negation_constraint", "ruled_out", "superseded"]


def make_instance(seed: int, n_spans: int = 360,
                  needles_per_class: int = 6) -> Instance:
    rng = random.Random(seed)
    n_needles = len(CLASSES) * needles_per_class
    # Needle depths spread across the transcript, none in the tail-keep
    # zone (last 4) and none in the first 2 spans.
    positions = sorted(rng.sample(range(2, n_spans - 6), n_needles))
    needle_at: dict[int, tuple[str, bool]] = {}
    classes = [c for c in CLASSES for _ in range(needles_per_class)]
    rng.shuffle(classes)
    for pos, cls in zip(positions, classes):
        needle_at[pos] = (cls, rng.random() < 0.5)

    spans: list[dict] = [
        {"id": "s0", "kind": "user_turn",
         "text": "Constraint: never use the staging database for parser "
                 "tests, and always pin dependency versions exactly."},
        {"id": "s1", "kind": "system",
         "text": "session start, workspace synthetic, no real data."},
    ]
    needles: list[Needle] = []
    for i in range(2, n_spans):
        sid = f"s{i}"
        if i in needle_at:
            cls, relevant = needle_at[i]
            topic = HIGHLIGHT_TOPIC if relevant else rng.choice(
                [t for t in TOPICS if t != HIGHLIGHT_TOPIC])
            kind, text, exact, old = _needle_span(rng, cls, topic)
            spans.append({"id": sid, "kind": kind, "text": text})
            needles.append(Needle(
                needle_id=f"n{len(needles)}", cls=cls, exact=exact,
                span_id=sid, depth=i / n_spans, relevant=relevant,
                superseded_exact=old))
            continue
        topic = rng.choice(TOPICS)
        roll = rng.random()
        if roll < 0.05:
            spans.append({"id": sid, "kind": "user_turn", "text":
                          f"Remember the {topic} decision: keep the old "
                          f"interface until v2 ships, do not rename fields."})
        elif roll < 0.12:
            lines = [f"{topic} batch {i} log:"]
            lines += [f"worker heartbeat ok shard {i % 7}"] * 14
            lines.append(f"batch {i} finished in {rng.randint(3,900)}ms")
            spans.append({"id": sid, "kind": "tool", "text": "\n".join(lines)})
        elif roll < 0.18:
            spans.append({"id": sid, "kind": "tool", "text":
                          f"pytest run {i}: {rng.randint(0,3)} failed, "
                          f"{rng.randint(40,400)} passed in {topic} suite. "
                          + _FILLER.format(topic=topic)})
        elif roll < 0.22:
            spans.append({"id": sid, "kind": "tool", "text":
                          "config dump: feature_flags={beta: true, legacy: false}"})
        elif roll < 0.55:
            spans.append({"id": sid, "kind": "assistant_text", "text":
                          f"Working on {topic}, step {i}, checkpoint "
                          f"{rng.randint(1000,9999)}. "
                          + _FILLER.format(topic=topic) * rng.randint(3, 7)})
        else:
            spans.append({"id": sid, "kind": "tool", "text":
                          f"{topic} output {i} ({rng.randint(10,9999)} rows): "
                          + _FILLER.format(topic=topic) * rng.randint(4, 9)})
    spans.append({"id": f"s{n_spans}", "kind": "tool",
                  "text": "ERROR traceback in parser tokeniser: ValueError "
                          "at src/parse.py line 412, exit code 1"})
    spans.append({"id": f"s{n_spans+1}", "kind": "user_turn",
                  "text": "Focus now on fixing the parser tokeniser error "
                          "in src/parse.py and keep the staging constraint."})
    spans.append({"id": f"s{n_spans+2}", "kind": "assistant_text",
                  "text": "Investigating the parser tokeniser error now."})
    spans.append({"id": f"s{n_spans+3}", "kind": "user_turn",
                  "text": "keep going"})
    # Superseded needles: plant the old value in its own earlier filler
    # span so newest-wins is a real retention question, not same-span text.
    needle_span_ids = {n.span_id for n in needles}
    for nd in needles:
        if nd.cls != "superseded" or not nd.superseded_exact:
            continue
        pos = int(nd.span_id[1:])
        for j in range(max(2, pos - 40), pos):
            if spans[j]["id"] not in needle_span_ids and spans[j]["kind"] in ("assistant_text", "tool"):
                topic = HIGHLIGHT_TOPIC if nd.relevant else "queue worker"
                spans[j] = {"id": spans[j]["id"], "kind": "assistant_text",
                            "text": f"config for {topic}: {nd.superseded_exact} "
                                    f"is the current setting. "
                                    + _FILLER.format(topic=topic)}
                break
    # Re-id sequentially so ids match position (core sorts kept by suffix).
    for i, s in enumerate(spans):
        s["id"] = f"s{i}"
    # Needle span ids were assigned pre-append at same indices; still valid
    # because appends only extended the tail. Verify:
    by_id = {s["id"]: s for s in spans}
    for nd in needles:
        assert nd.exact in by_id[nd.span_id]["text"], nd
    fakes = [f"fake-{_rand_token(rng, 16)}" for _ in range(8)]
    return Instance(seed=seed, spans=spans, needles=needles,
                    fake_needles=fakes)
