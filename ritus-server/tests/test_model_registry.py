import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import model_registry  # noqa: E402


def _touch(path, data=b"x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


def test_missing_folder_means_no_models(tmp_path):
    assert model_registry.scan_custom_models(str(tmp_path)) == {}


def test_scans_only_mlmodel_files(tmp_path):
    root = str(tmp_path)
    custom = model_registry.custom_models_dir(root)
    _touch(os.path.join(custom, "tridis_plus.mlmodel"))
    _touch(os.path.join(custom, "Catmus_plus.MLMODEL"))
    _touch(os.path.join(custom, ".hidden.mlmodel"))
    _touch(os.path.join(custom, "notes.txt"))
    os.makedirs(os.path.join(custom, "sub.mlmodel"))
    found = model_registry.scan_custom_models(root)
    assert list(found) == ["custom/Catmus_plus.MLMODEL", "custom/tridis_plus.mlmodel"]
    assert found["custom/tridis_plus.mlmodel"] == os.path.join(custom, "tridis_plus.mlmodel")


def test_label_and_prefix():
    assert model_registry.is_custom_model("custom/catmus_plus.mlmodel")
    assert not model_registry.is_custom_model("catmus-medieval.mlmodel")
    assert not model_registry.is_custom_model(None)
    assert model_registry.custom_model_label("custom/catmus_plus.mlmodel") == "catmus_plus (custom)"


def test_cache_key_changes_when_file_replaced(tmp_path):
    path = str(tmp_path / "m.mlmodel")
    _touch(path, b"a")
    first = model_registry.model_cache_key("custom/m.mlmodel", path)
    _touch(path, b"bb")
    assert model_registry.model_cache_key("custom/m.mlmodel", path) != first


def test_detects_safetensors_format(tmp_path):
    import json
    header = json.dumps({"__metadata__": {"kraken_meta": "{}"}}).encode()
    st = tmp_path / "new.mlmodel"
    st.write_bytes(len(header).to_bytes(8, "little") + header)
    coreml = tmp_path / "old.mlmodel"
    coreml.write_bytes(bytes.fromhex("080212f185010a160a05696e707574"))
    assert model_registry.is_safetensors_file(str(st))
    assert not model_registry.is_safetensors_file(str(coreml))
    assert not model_registry.is_safetensors_file(str(tmp_path / "missing.mlmodel"))
