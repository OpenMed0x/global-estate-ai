"""数据源适配器：示例实现 + 真实 API 预留接口。"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from ..config import settings
from .sample_data import LOCATIONS


class BaseDataSource(ABC):
    """所有数据源必须实现这两个方法，字段映射到统一指标字典。"""

    @abstractmethod
    def list_locations(self) -> list[dict[str, Any]]:
        """返回地段列表，每项至少包含 id/city/country/region/neighborhood/metrics。"""

    @abstractmethod
    def get_location(self, key: str) -> dict[str, Any] | None:
        """按 id 或别名返回单个地段，找不到返回 None。"""


class SampleDataSource(BaseDataSource):
    def __init__(self) -> None:
        self._data = LOCATIONS

    def list_locations(self) -> list[dict[str, Any]]:
        return [dict(item) for item in self._data]

    def get_location(self, key: str) -> dict[str, Any] | None:
        key = (key or "").strip().lower()
        if not key:
            return None
        for item in self._data:
            candidates = [item["id"], item["city"], item["neighborhood"], item["region"], item["country"], *item.get("aliases", [])]
            if any(key == str(c).lower() or key in str(c).lower() or str(c).lower() in key for c in candidates if c):
                return dict(item)
        return None


class HttpDataSource(BaseDataSource):
    """真实数据源占位适配器。

    接入步骤：
    1. 在子类中实现 list_locations / get_location，将第三方字段映射到 METRIC_DEFINITIONS 的键；
    2. 缺失指标填 None，评分引擎会自动跳过；
    3. 将 DATA_SOURCE 改为 http，并在 create 时传入配置。
    """

    def __init__(self, base_url: str, api_key: str | None = None, timeout: float = 15.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout

    def list_locations(self) -> list[dict[str, Any]]:
        raise NotImplementedError("请在子类中实现真实数据源的 list_locations")

    def get_location(self, key: str) -> dict[str, Any] | None:
        raise NotImplementedError("请在子类中实现真实数据源的 get_location")


def get_source(name: str | None = None) -> BaseDataSource:
    source_name = (name or settings.data_source).lower()
    if source_name in {"sample", "demo", "示例"}:
        return SampleDataSource()
    if source_name in {"http", "api", "real"}:
        return HttpDataSource(base_url="http://127.0.0.1:9000")
    raise ValueError(f"未知数据源: {source_name}")
