"""Custom kraken recognition models dropped into ``models/custom/``.

No configuration file: every ``*.mlmodel`` in that folder is a model. Its id
is ``custom/<file name>`` - the prefix keeps it apart from the built-in models
(a retrained ``catmus-medieval.mlmodel`` can sit next to the original) and is
also its path relative to ``models/``. The folder is scanned again whenever
the model list is asked for, so adding, replacing or removing a file needs no
restart.
"""
import os

CUSTOM_PREFIX = "custom/"
MODEL_EXTENSION = ".mlmodel"


def custom_models_dir(models_root="models"):
    return os.path.join(models_root, "custom")


def is_custom_model(model_name):
    return isinstance(model_name, str) and model_name.startswith(CUSTOM_PREFIX)


def custom_model_label(model_name):
    """``custom/catmus_plus.mlmodel`` -> ``catmus_plus (custom)``."""
    stem = model_name[len(CUSTOM_PREFIX):] if is_custom_model(model_name) else model_name
    if stem.endswith(MODEL_EXTENSION):
        stem = stem[: -len(MODEL_EXTENSION)]
    return f"{stem} (custom)"


def scan_custom_models(models_root="models"):
    """{model id: path} for every model file in ``models/custom/``, sorted by
    name. Hidden files, sub-folders and other extensions are ignored; a
    missing folder means no custom models."""
    folder = custom_models_dir(models_root)
    try:
        names = sorted(os.listdir(folder), key=str.lower)
    except OSError:
        return {}
    found = {}
    for name in names:
        path = os.path.join(folder, name)
        if name.startswith(".") or not name.lower().endswith(MODEL_EXTENSION) or not os.path.isfile(path):
            continue
        found[CUSTOM_PREFIX + name] = path
    return found


def model_cache_key(model_name, path):
    """Identifies the loaded weights: a model file replaced under the same
    name (retrained) gets a new key, so it is loaded again."""
    try:
        stat = os.stat(path)
        return (model_name, path, stat.st_mtime_ns, stat.st_size)
    except OSError:
        return (model_name, path, None, None)


# --------------------------------------------------------------------------- #
# Loading: kraken < 7 reads only the CoreML (protobuf) .mlmodel format, while
# models trained or fine-tuned with kraken 7 are saved as safetensors (an
# 8-byte header length, a JSON header with "__metadata__", then the weights),
# even under the .mlmodel extension. Both are accepted here.
# --------------------------------------------------------------------------- #

def is_safetensors_file(path):
    """True for a safetensors file: little-endian u64 header size followed
    by a JSON header that starts with '{'."""
    try:
        with open(path, "rb") as f:
            head = f.read(9)
            if len(head) < 9:
                return False
            size = int.from_bytes(head[:8], "little")
            return 0 < size < 100 * 1024 * 1024 and head[8:9] == b"{"
    except OSError:
        return False


def _load_safetensors_vgsl(path):
    """TorchVGSLModel (recognition) from a kraken 7 safetensors file, built
    with the installed kraken's own layers from the VGSL spec in its
    metadata."""
    import json
    from safetensors import safe_open
    from kraken.lib.codec import PytorchCodec
    from kraken.lib.vgsl import TorchVGSLModel

    with safe_open(path, framework="pt") as f:
        meta = json.loads((f.metadata() or {}).get("kraken_meta") or "{}")
        # One file can hold several models; take the recognition one.
        entries = [(uid, m) for uid, m in meta.items()
                   if isinstance(m, dict) and m.get("_model") == "TorchVGSLModel"
                   and "recognition" in (m.get("model_type") or m.get("_tasks") or [])]
        if not entries:
            raise ValueError(f"{path}: no kraken recognition model in the safetensors metadata")
        uid, m = entries[0]
        prefix = f"{uid}.nn."
        state = {k[len(prefix):]: f.get_tensor(k) for k in f.keys() if k.startswith(prefix)}

    nn = TorchVGSLModel(m["vgsl"])
    nn.nn.load_state_dict(state, strict=True)
    if m.get("codec"):
        nn.add_codec(PytorchCodec(m["codec"]))
    nn.user_metadata = {"accuracy": [], "metrics": [], "seg_type": "bbox", "one_channel_mode": "1",
                        "model_type": None, "hyper_params": {}, "legacy_polygons": True}
    nn.user_metadata.update({k: v for k, v in m.items()
                             if not k.startswith("_") and k not in ("codec", "vgsl")})
    # kraken 7 stores a list of tasks, kraken 6 a single string.
    if isinstance(nn.user_metadata.get("model_type"), list):
        nn.user_metadata["model_type"] = "recognition"
    return nn


def load_recognizer(path, device="cpu"):
    """kraken TorchSeqRecognizer from either model format."""
    from kraken.lib.models import TorchSeqRecognizer, load_any

    if not is_safetensors_file(path):
        return load_any(path, device=device)
    nn = _load_safetensors_vgsl(path)
    nn.eval()
    seq = TorchSeqRecognizer(nn, train=False, device=device)
    seq.kind = "vgsl"
    return seq
