import hashlib
import os
import pytest
from solution import MultipartUploadManager


def test_out_of_order_merge_binary_exact(tmp_path):
    mgr = MultipartUploadManager(str(tmp_path))
    chunks = [bytes([i]) * (500 + i) + os.urandom(37) for i in range(5)]
    whole = b"".join(chunks)
    uid = mgr.init_upload("bin.dat", 5, hashlib.md5(whole).hexdigest())
    assert mgr.is_instant_upload(uid) is False
    # 乱序上传 [3, 0, 4, 1, 2]
    for idx in (3, 0, 4, 1):
        got_md5 = mgr.upload_chunk(uid, idx, chunks[idx])
        assert got_md5 == hashlib.md5(chunks[idx]).hexdigest()
    assert mgr.list_uploaded_chunks(uid) == [0, 1, 3, 4]
    # 缺下标 2，complete 报错且消息含 "2"
    with pytest.raises(ValueError) as ei:
        mgr.complete_upload(uid)
    assert "2" in str(ei.value)
    mgr.upload_chunk(uid, 2, chunks[2])
    assert mgr.list_uploaded_chunks(uid) == [0, 1, 2, 3, 4]
    assert mgr.complete_upload(uid) == whole


def test_md5_mismatch_rejected_and_bounds(tmp_path):
    mgr = MultipartUploadManager(str(tmp_path))
    uid = mgr.init_upload("f.bin", 3)
    with pytest.raises(ValueError):
        mgr.upload_chunk(uid, 0, b"abc", expected_md5="0" * 32)
    assert mgr.list_uploaded_chunks(uid) == []
    with pytest.raises(ValueError):
        mgr.upload_chunk(uid, 5, b"abc")
    # 重复上传覆盖幂等
    mgr.upload_chunk(uid, 0, b"aa")
    mgr.upload_chunk(uid, 0, b"ab")
    assert mgr.list_uploaded_chunks(uid) == [0]


def test_instant_upload_second_time(tmp_path):
    mgr = MultipartUploadManager(str(tmp_path))
    payload = b"Hello instant-upload payload" * 50
    md5_all = hashlib.md5(payload).hexdigest()
    half = len(payload) // 2
    u1 = mgr.init_upload("part", 2, md5_all)
    mgr.upload_chunk(u1, 1, payload[half:])
    mgr.upload_chunk(u1, 0, payload[:half])
    assert mgr.complete_upload(u1) == payload
    # 第二次初始化相同 MD5 -> 秒传
    u2 = mgr.init_upload("part_copy", 2, md5_all)
    assert mgr.is_instant_upload(u2) is True
    assert mgr.complete_upload(u2) == payload
