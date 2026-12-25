"""Odysseus Companion: read from a model file how much memory it needs.

A GGUF file starts with its settings and a list of its parts. That is enough to work out
how long a conversation can be before the laptop runs out of memory.
"""

import struct
from pathlib import Path

GB = 1 << 30
# llama.cpp leaves parts above this size on the disk and reads them when needed.
LAZY_BYTES = 4 * GB
OVERHEAD_BYTES = 3 * GB // 2
# One value in the q8_0 cache takes 34 bytes per 32 values.
CACHE_BYTES = 34 / 32
CONTEXTS = (262144, 196608, 131072, 98304, 65536, 49152, 32768, 16384, 8192)
# The ones to choose from. Shorter ones are too short for the work of Odysseus.
OFFERED = (262144, 131072, 65536, 32768)
MAX_ITEMS = 5_000_000
NUMBERS = {0: "<B", 1: "<b", 2: "<H", 3: "<h", 4: "<I", 5: "<i", 6: "<f", 7: "<?"}
NUMBERS |= {10: "<Q", 11: "<q", 12: "<d"}
STRING, ARRAY = 8, 9


class Reader:
    def __init__(self, file):
        self._file = file

    def bytes(self, size):
        content = self._file.read(size)
        if len(content) != size:
            raise ValueError("The model file is cut off.")
        return content

    def number(self, form):
        return struct.unpack(form, self.bytes(struct.calcsize(form)))[0]

    def count(self):
        found = self.number("<Q")
        if found > MAX_ITEMS:
            raise ValueError("The model file is damaged.")
        return found

    def value(self, kind):
        if kind in NUMBERS:
            return self.number(NUMBERS[kind])
        if kind == STRING:
            return self.bytes(self.count()).decode("utf-8", "replace")
        if kind != ARRAY:
            raise ValueError("The model file has an unknown setting.")
        inner, length = self.number("<I"), self.count()
        if inner in NUMBERS:
            form = NUMBERS[inner]
            content = self.bytes(struct.calcsize(form) * length)
            return [item[0] for item in struct.iter_unpack(form, content)]
        return [self.value(inner) for _ in range(length)]


def read_header(path):
    """Return the settings of a model file and the size of each of its parts."""
    with path.open("rb") as file:
        reader = Reader(file)
        if reader.bytes(4) != b"GGUF" or reader.number("<I") not in (2, 3):
            raise ValueError("This is not a model file for llama.cpp.")
        parts, settings = reader.count(), {}
        for _ in range(reader.count()):
            name = reader.value(STRING)
            settings[name] = reader.value(reader.number("<I"))
        starts = []
        for _ in range(parts):
            reader.value(STRING)
            for _ in range(reader.number("<I")):
                reader.number("<Q")
            reader.number("<I")
            starts.append(reader.number("<Q"))
        data = file.tell()
    ends = [*sorted(starts)[1:], path.stat().st_size - data] if starts else []
    return settings, [end - start for start, end in zip(sorted(starts), ends, strict=True)]


def overhead(resident):
    """Return what llama.cpp takes on top of the model and the conversation.

    Measured on an RTX Spark: up to 2 GB for a model of 0.6 GB, 8 GB for one of 20 GB.
    """
    return OVERHEAD_BYTES + resident * 3 // 10


def needs(files):
    """Work out the memory for the model itself and for each word of the conversation."""
    settings, resident = {}, 0
    for file in files:
        found, parts = read_header(Path(file))
        settings = settings or found
        resident += Path(file).stat().st_size - sum(size for size in parts if size > LAZY_BYTES)
    kind = settings.get("general.architecture", "")

    def setting(name, fallback=0):
        return settings.get(f"{kind}.{name}", fallback)

    heads = setting("attention.head_count")
    shared = setting("attention.head_count_kv", heads)
    layers = setting("block_count")
    most_heads = max(heads, default=0) if isinstance(heads, list) else heads
    width = setting("embedding_length") // most_heads if most_heads else 0
    values = setting("attention.key_length", width) + setting("attention.value_length", width)
    # Some models remember the conversation in only a few of their layers.
    drafts, every = setting("nextn_predict_layers"), setting("full_attention_interval")
    if recurrent := setting("attention.recurrent_layers"):
        layers = recurrent.count(False)
    elif every:
        layers = (layers - drafts) // every + drafts
    total = sum(shared) if isinstance(shared, list) else shared * layers
    return {
        "resident": resident,
        "per_token": round(total * values * CACHE_BYTES),
        "longest": setting("context_length"),
        "drafts": bool(drafts),
    }


def context_choices(need, extra, room):
    """Return the lengths a person can choose, with the memory of each and whether it fits."""
    longest = need["longest"] or CONTEXTS[-1]
    left = room - need["resident"] - extra - overhead(need["resident"])
    offered = OFFERED if longest >= OFFERED[-2] else CONTEXTS
    return [
        {"size": size, "bytes": size * need["per_token"], "fits": size * need["per_token"] <= left}
        for size in offered
        if size <= longest
    ]


def context_size(need, extra, room, most=0):
    """Choose the longest conversation that fits in the room that is left, up to what was chosen."""
    longest = min(need["longest"] or CONTEXTS[-1], most or CONTEXTS[0])
    left = room - need["resident"] - extra - overhead(need["resident"])
    for size in CONTEXTS:
        if size <= longest and size * need["per_token"] <= left:
            return size
    return min(longest, CONTEXTS[-1])
