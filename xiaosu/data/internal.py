"""模拟企业内部业务系统 API（员工花名册、考勤打卡、销售订单，北京时间 UTC+8）。"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from fastapi import APIRouter, HTTPException, Query

from .models import Attendance, AttendanceResult, Employee, EmployeesResult, Order, OrdersResult

router = APIRouter(prefix="/api", tags=["内部业务系统"])
CHINA_TZ = timezone(timedelta(hours=8))

# (编号, 姓名, 部门, 职级, 入职日期)
PEOPLE: tuple[tuple[str, str, str, str, date], ...] = (
    ("001", "张三", "研发部", "P5", date(2023, 3, 15)),
    ("002", "李四", "质量部", "P6", date(2019, 7, 1)),
    ("003", "王五", "运营部", "P5", date(2024, 1, 10)),
    ("004", "赵敏", "财务部", "P6", date(2020, 5, 18)),
    ("005", "孙悦", "销售部", "P5", date(2022, 9, 1)),
    ("006", "周一", "采购部", "P4", date(2025, 1, 15)),
    ("007", "吴宁", "研发部", "P7", date(2016, 4, 20)),
    ("008", "郑婷", "研发部", "P5", date(2023, 11, 6)),
    ("009", "冯阳", "市场部", "P5", date(2021, 8, 12)),
    ("010", "陈晨", "人事部", "P6", date(2020, 2, 24)),
    ("011", "许平", "生产部", "P4", date(2024, 6, 3)),
    ("012", "杨青", "售后部", "P5", date(2022, 3, 21)),
)


def _to_employee(item: tuple[str, str, str, str, date]) -> Employee:
    eid, name, dept, level, hire_date = item
    return Employee(
        id=eid,
        name=name,
        dept=dept,
        level=level,
        hire_date=hire_date,
        email=f"emp{eid}@corp.example.com",
    )


def business_today() -> date:
    return datetime.now(CHINA_TZ).date()


def check_window(start: date, end: date) -> None:
    if end < start or (end - start).days > 92:
        raise HTTPException(422, "请输入起止顺序正确且跨度不超过 92 天的日期区间。")


def available_days(start: date, end: date):
    today = business_today()
    cursor = max(start, today - timedelta(days=27))
    while cursor <= min(end, today):
        yield cursor
        cursor += timedelta(days=1)


@router.get("/employees", response_model=EmployeesResult)
def search_employees(
    name: str | None = Query(default=None, max_length=50),
    dept: str | None = Query(default=None, max_length=50),
) -> EmployeesResult:
    """按姓名或部门筛选员工列表，支持「张三今天来上班了吗」等按人名查询。"""
    q_name = (name or "").strip()
    q_dept = (dept or "").strip()
    matched: list[Employee] = []
    for item in PEOPLE:
        emp = _to_employee(item)
        if q_name and q_name not in emp.name:
            continue
        if q_dept and q_dept not in emp.dept:
            continue
        matched.append(emp)
    return EmployeesResult(rows=matched)


@router.get("/employee/{id}", response_model=Employee)
def get_employee(id: str) -> Employee:
    for item in PEOPLE:
        if item[0] == id:
            return _to_employee(item)
    raise HTTPException(404, f"未找到员工编号 {id}。")


@router.get("/attendance", response_model=AttendanceResult)
def get_attendance(id: str, start: date, end: date) -> AttendanceResult:
    emp = get_employee(id)
    check_window(start, end)
    today = business_today()
    rows: list[Attendance] = []
    for day in available_days(start, end):
        weekday = day.weekday()
        if weekday > 4:
            continue
        leave = weekday == (int(id) + 2) % 5
        late = not leave and weekday == (int(id) + 1) % 5
        # 当日尚未下班前签退为空，且 001 周三请假、周二迟到
        check_out = None if leave or day == today else ("20:45" if weekday == 1 else "18:05")
        rows.append(
            Attendance(
                emp_id=id,
                date=day,
                check_in=None if leave else ("09:18" if late else "08:55"),
                check_out=check_out,
                status="leave" if leave else ("late" if late else "present"),
            )
        )
    attended = len({r.date for r in rows if r.check_in})
    late_days = sum(1 for r in rows if r.status == "late")
    leave_days = sum(1 for r in rows if r.status == "leave")
    return AttendanceResult(
        emp_id=emp.id,
        emp_name=emp.name,
        rows=rows,
        attended_days=attended,
        late_days=late_days,
        leave_days=leave_days,
    )


@router.get("/orders", response_model=OrdersResult)
def get_orders(start: date, end: date) -> OrdersResult:
    check_window(start, end)
    rows: list[Order] = []
    for day in available_days(start, end):
        # 周一至周五每日 2 笔，周六 1 笔，周日 0 笔；每周四第 2 笔为全额退款订单
        count = 2 if day.weekday() < 5 else int(day.weekday() == 5)
        for seq in range(1, count + 1):
            rows.append(
                Order(
                    id=f"O{day:%Y%m%d}{seq:02}",
                    date=day,
                    amount=1000 + 100 * day.weekday() + seq * 10,
                    status="refunded" if (day.weekday(), seq) == (3, 2) else "paid",
                    customer=("华东智能客户" if seq == 1 else "江南制造客户"),
                )
            )
    paid = [r for r in rows if r.status == "paid"]
    refunded = [r for r in rows if r.status == "refunded"]
    gross = sum((Decimal(r.amount) for r in rows), Decimal("0.00"))
    ref_sum = sum((Decimal(r.amount) for r in refunded), Decimal("0.00"))
    net = sum((Decimal(r.amount) for r in paid), Decimal("0.00"))
    return OrdersResult(
        rows=rows,
        count=len(rows),
        paid_count=len(paid),
        refunded_count=len(refunded),
        gross_amount=f"{gross:.2f}",
        refunded_amount=f"{ref_sum:.2f}",
        net_amount=f"{net:.2f}",
    )
