"""A transcript that grows while it's being snapshotted must still give a valid blob."""
import threading

from jarvis import blobs


def test_put_of_a_growing_file_is_consistent(tmp_path):
    src = tmp_path / "t.jsonl"
    src.write_bytes(b"x" * 5_000_000)
    stop = threading.Event()

    def grow():
        with open(src, "ab") as f:
            while not stop.is_set():
                f.write(b"y" * 1000)
    t = threading.Thread(target=grow)
    t.start()
    try:
        digests = [blobs.put(str(tmp_path / "b"), str(src)) for _ in range(5)]
    finally:
        stop.set()
        t.join()
    assert all(blobs.get(str(tmp_path / "b"), d) is not None for d in digests)
