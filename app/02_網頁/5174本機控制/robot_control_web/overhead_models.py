"""Local 08 model catalog and explicit detector-class roles."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path


BUILTIN_CLASSES = ["NG-correcton-tape", "correction-tape", "defect", "eraser"]
BUILTIN_MAPPING = {
    "NG-correcton-tape": {"role": "defective_product", "product": "correction-tape"},
    "correction-tape": {"role": "product", "product": "correction-tape"},
    "defect": {"role": "defect"},
    "eraser": {"role": "product", "product": "eraser"},
}
SUPPORTED_TASKS = {"detect"}
MAX_MODEL_BYTES = 250 * 1024 * 1024


def inspect_ultralytics_model(project_root: Path, path: Path):
    """Inspect a trusted local checkpoint in the vision Python process."""
    executable = project_root / ".vision-venv" / "Scripts" / "python.exe"
    if not executable.is_file():
        raise ValueError("08 vision Python is unavailable; install vision-requirements.txt first.")
    code = (
        "import json,sys; from ultralytics import YOLO; "
        "model=YOLO(sys.argv[1]); "
        "print('OVERHEAD_MODEL_META='+json.dumps("
        "{'task':model.task,'classes':[str(model.names[i]) for i in sorted(model.names)]},"
        "ensure_ascii=False))"
    )
    try:
        completed = subprocess.run(
            [str(executable), "-c", code, str(path)], cwd=project_root,
            capture_output=True, text=True, timeout=90, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ValueError(f"Cannot inspect this model: {error}") from error
    if completed.returncode:
        detail = completed.stderr.strip().splitlines()
        raise ValueError(f"Cannot load this model: {detail[-1] if detail else 'unknown error'}")
    line = next((part.removeprefix("OVERHEAD_MODEL_META=")
                 for part in reversed(completed.stdout.splitlines())
                 if part.startswith("OVERHEAD_MODEL_META=")), None)
    if line is None:
        raise ValueError("Model did not report its task and class names.")
    try:
        metadata = json.loads(line)
    except ValueError as error:
        raise ValueError("Model metadata is invalid.") from error
    return metadata


def validate_mapping(classes, mapping):
    if not isinstance(mapping, dict) or set(mapping) != set(classes):
        raise ValueError("Assign a role to every model class before opening 08.")
    products = 0
    cleaned = {}
    for class_name in classes:
        item = mapping[class_name]
        if not isinstance(item, dict):
            raise ValueError(f"Invalid role for {class_name}.")
        role = item.get("role")
        if role not in {"product", "defective_product", "defect", "ignore"}:
            raise ValueError(f"Choose a role for {class_name}.")
        if role in {"product", "defective_product"}:
            product = str(item.get("product", "")).strip()
            if not product or len(product) > 80:
                raise ValueError(f"Enter a product category for {class_name}.")
            cleaned[class_name] = {"role": role, "product": product}
            products += 1
        else:
            cleaned[class_name] = {"role": role}
    if products == 0:
        raise ValueError("At least one class must be a whole product.")
    return cleaned


class OverheadModelCatalog:
    def __init__(self, project_root: Path, inspector=None):
        self.project_root = Path(project_root)
        self.root = self.project_root / "models"
        self.upload_root = self.root / "user"
        self.manifest_path = self.root / "overhead_catalog.json"
        self.inspector = inspector or (lambda path: inspect_ultralytics_model(self.project_root, path))

    def _manifest(self):
        if not self.manifest_path.exists():
            return {"version": 1, "uploads": {}}
        data = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("uploads"), dict):
            raise ValueError("08 model catalog is invalid.")
        return data

    def _save(self, data):
        self.root.mkdir(parents=True, exist_ok=True)
        temporary = self.manifest_path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(self.manifest_path)

    def list_models(self):
        entries = []
        if (self.root / "best_9.pt").is_file():
            entries.append({"id": "best_9", "name": "best (9).pt", "task": "detect",
                            "classes": BUILTIN_CLASSES, "mapping": BUILTIN_MAPPING,
                            "mapping_ready": True, "builtin": True})
        for model_id, item in self._manifest()["uploads"].items():
            if (self.upload_root / f"{model_id}.pt").is_file():
                entries.append({**item, "id": model_id, "builtin": False,
                                "mapping_ready": self.mapping_ready(item)})
        return entries

    @staticmethod
    def mapping_ready(item):
        try:
            validate_mapping(item["classes"], item.get("mapping"))
            return True
        except (KeyError, ValueError):
            return False

    def get(self, model_id: str):
        entry = next((item for item in self.list_models() if item["id"] == model_id), None)
        if entry is None:
            raise ValueError("Selected 08 model is missing; choose an available model.")
        path = self.root / "best_9.pt" if model_id == "best_9" else self.upload_root / f"{model_id}.pt"
        return {**entry, "path": path}

    def register_temp(self, source: Path, original_name: str):
        filename = os.path.basename(str(original_name).replace("\\", "/"))
        if not filename.lower().endswith(".pt") or len(filename) > 160:
            raise ValueError("Choose an Ultralytics .pt model file.")
        source = Path(source)
        size = source.stat().st_size
        if size < 1 or size > MAX_MODEL_BYTES:
            raise ValueError("Model must be between 1 byte and 250 MB.")
        digest = hashlib.sha256()
        with source.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        model_id = "user_" + digest.hexdigest()[:20]
        metadata = self.inspector(source)
        task = metadata.get("task")
        classes = metadata.get("classes")
        if task not in SUPPORTED_TASKS:
            raise ValueError(f"Model task {task!r} is not supported by 08 yet; use a detect model.")
        if not isinstance(classes, list) or not classes or any(not isinstance(name, str) or not name for name in classes):
            raise ValueError("Model has no usable class names.")
        if len(set(name.strip().lower() for name in classes)) != len(classes):
            raise ValueError("Model class names must be distinct, including letter case.")
        self.upload_root.mkdir(parents=True, exist_ok=True)
        target = self.upload_root / f"{model_id}.pt"
        if not target.exists():
            source.replace(target)
        data = self._manifest()
        data["uploads"][model_id] = {
            "name": filename, "task": task, "classes": classes,
            "sha256": digest.hexdigest(),
            "mapping": data["uploads"].get(model_id, {}).get("mapping", {}),
        }
        self._save(data)
        return self.get(model_id)

    def set_mapping(self, model_id: str, mapping):
        if model_id == "best_9":
            raise ValueError("The built-in model mapping is already configured.")
        data = self._manifest()
        item = data["uploads"].get(model_id)
        if item is None:
            raise ValueError("Selected 08 model is missing.")
        item["mapping"] = validate_mapping(item["classes"], mapping)
        self._save(data)
        return self.get(model_id)
