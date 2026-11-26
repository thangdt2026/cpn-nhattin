import time
from typing import Any, Callable, Dict, Optional

_STORE: Dict[str, Dict[str, Any]] = {}


def get_or_set(key: str, ttl_seconds: int, loader: Callable[[], Any]) -> Any:
    """Lấy dữ liệu từ RAM nếu còn hạn; ngược lại gọi loader() và lưu lại."""
    now = time.time()
    item = _STORE.get(key)
    if item and (now - item["ts"]) < ttl_seconds:
        return item["data"]

    data = loader()
    _STORE[key] = {"ts": now, "data": data}
    return data


def invalidate(key: str) -> None:
    """Xóa cache một khóa cụ thể khi dữ liệu vừa được cập nhật."""
    _STORE.pop(key, None)


def invalidate_prefix(prefix: str) -> None:
    """Xóa toàn bộ các khóa bắt đầu bằng prefix."""
    for k in list(_STORE.keys()):
        if k.startswith(prefix):
            _STORE.pop(k, None)