import hashlib
from pathlib import Path


class MultipartUploadManager:
    def __init__(self, storage_dir: str):
        self.root = Path(storage_dir)
        self.root.mkdir(parents=True, exist_ok=True)
        self._tasks: dict[str, dict] = {}
        self._completed_md5: dict[str, Path] = {}
        self._counter = 0

    def init_upload(self, file_name: str, total_chunks: int, file_md5: str | None = None) -> str:
        if total_chunks <= 0:
            raise ValueError("total_chunks must be positive")
        self._counter += 1
        uid = f"upload_{self._counter}"
        tdir = self.root / uid
        tdir.mkdir(parents=True, exist_ok=True)
        instant_file = self._completed_md5.get(file_md5) if file_md5 else None
        self._tasks[uid] = {"dir": tdir, "n": total_chunks, "md5": file_md5, "instant_file": instant_file}
        return uid

    def _task(self, uid: str) -> dict:
        t = self._tasks.get(uid)
        if t is None:
            raise ValueError("upload_id not found")
        return t

    def is_instant_upload(self, upload_id: str) -> bool:
        return self._task(upload_id)["instant_file"] is not None

    def upload_chunk(self, upload_id: str, chunk_index: int, data: bytes, expected_md5: str | None = None) -> str:
        t = self._task(upload_id)
        if not (0 <= chunk_index < t["n"]):
            raise ValueError("chunk_index out of range")
        actual = hashlib.md5(data).hexdigest()
        if expected_md5 is not None and actual != expected_md5.lower():
            raise ValueError("chunk md5 mismatch")
        (t["dir"] / f"{chunk_index}.part").write_bytes(data)
        return actual

    def list_uploaded_chunks(self, upload_id: str) -> list[int]:
        t = self._task(upload_id)
        out = []
        for p in t["dir"].glob("*.part"):
            out.append(int(p.stem))
        return sorted(out)

    def complete_upload(self, upload_id: str) -> bytes:
        t = self._task(upload_id)
        if t["instant_file"] is not None and t["instant_file"].exists():
            return t["instant_file"].read_bytes()
        missing = [i for i in range(t["n"]) if not (t["dir"] / f"{i}.part").exists()]
        if missing:
            raise ValueError(f"missing chunk indices: {missing}")
        data = b"".join((t["dir"] / f"{i}.part").read_bytes() for i in range(t["n"]))
        out_path = t["dir"] / "merged.bin"
        out_path.write_bytes(data)
        md5_all = t["md5"] or hashlib.md5(data).hexdigest()
        self._completed_md5[md5_all] = out_path
        t["instant_file"] = out_path
        return data
