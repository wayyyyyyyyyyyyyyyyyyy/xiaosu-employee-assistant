"""知识库与模拟内部业务 API 的强类型数据结构。"""

from __future__ import annotations

from datetime import date
from pydantic import BaseModel, Field


class Passage(BaseModel):
    """文档抽取后的单个带定位原文片段。"""

    location: str
    text: str


class DocRecord(BaseModel):
    """知识库文档元数据。"""

    id: int
    doc_id: int
    filename: str
    title: str
    status: str
    sha256: str
    error: str = ""
    chunk_count: int = 0
    unchanged: bool = False


class ChunkRecord(BaseModel):
    """知识库中的单个可引用段落。"""

    doc_id: int
    chunk_id: int
    title: str
    location: str
    text: str
    url: str


class SearchHit(ChunkRecord):
    """附带检索得分与命中详情的检索结果。"""

    score: float = 0.0


class Employee(BaseModel):
    """员工档案。"""

    id: str
    name: str
    dept: str
    level: str
    hire_date: date
    email: str


class EmployeesResult(BaseModel):
    """员工列表查询结果。"""

    rows: list[Employee] = Field(default_factory=list)


class Attendance(BaseModel):
    """单日考勤记录。"""

    emp_id: str
    date: date
    check_in: str | None
    check_out: str | None
    status: str


class AttendanceResult(BaseModel):
    """考勤明细及聚合统计。"""

    emp_id: str
    emp_name: str
    rows: list[Attendance] = Field(default_factory=list)
    attended_days: int = 0
    late_days: int = 0
    leave_days: int = 0


class Order(BaseModel):
    """单笔销售订单。"""

    id: str
    date: date
    amount: int
    currency: str = "CNY"
    status: str
    customer: str


class OrdersResult(BaseModel):
    """订单明细及精确汇总统计。"""

    rows: list[Order] = Field(default_factory=list)
    count: int = 0
    paid_count: int = 0
    refunded_count: int = 0
    gross_amount: str = "0.00"
    refunded_amount: str = "0.00"
    net_amount: str = "0.00"
