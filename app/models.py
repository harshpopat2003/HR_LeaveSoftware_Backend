"""Database tables. The design is in 'HR backend: database design for approval'.

Rules kept by the database itself:
- check constraints on every closed set (category, status, document type),
- the department of an employee belongs to the same company (composite foreign key),
- no two pending/approved leaves of one employee overlap (exclusion constraint, created in the migration),
- audit_log is append only (trigger, created in the migration).
"""

import secrets
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Table,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, CITEXT, JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base

DOC_TYPES = ("passport", "emirates_id", "visit_visa", "residence_visa", "work_permit")
LEAVE_STATUSES = ("pending", "approved", "rejected", "cancelled")
EMPLOYEE_STATUSES = ("active", "inactive", "left")


REF_ALPHABET = "abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O, 1/l/I look-alikes
REF_LENGTH = 10


def new_ref() -> str:
    """A random code that stands for a record in page addresses, instead of its counting number
    (S, 2026-12-12: no numbers in the address). Never changes once given."""
    while True:
        ref = "".join(secrets.choice(REF_ALPHABET) for _ in range(REF_LENGTH))
        if not ref.isdigit():  # all digits would read as an id
            return ref


def _in(col: str, values: tuple[str, ...]) -> str:
    return f"{col} IN ({', '.join(repr(v) for v in values)})"


class Timestamps:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class Tracked(Timestamps):
    created_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"))
    updated_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"))


# ---------------------------------------------------------------- companies and departments
class Company(Tracked, Base):
    __tablename__ = "companies"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    code: Mapped[str] = mapped_column(String(10), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))


class Department(Tracked, Base):
    __tablename__ = "departments"
    __table_args__ = (
        UniqueConstraint("company_id", "name", name="uq_departments_company_name"),
        UniqueConstraint("id", "company_id", name="uq_departments_id_company"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    company_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("companies.id", ondelete="RESTRICT"), nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    company: Mapped[Company] = relationship(lazy="joined")


# ---------------------------------------------------------------- employees and documents
class Employee(Tracked, Base):
    __tablename__ = "employees"
    __table_args__ = (
        ForeignKeyConstraint(
            ["department_id", "company_id"],
            ["departments.id", "departments.company_id"],
            name="fk_employees_department_same_company",
            ondelete="RESTRICT",
        ),
        CheckConstraint("category IN ('A', 'B', 'C')", name="ck_employees_category"),
        CheckConstraint(_in("status", EMPLOYEE_STATUSES), name="ck_employees_status"),
        CheckConstraint(
            "leaving_date IS NULL OR leaving_date >= joining_date", name="ck_employees_leaving_after_joining"
        ),
        Index("ix_employees_company_status", "company_id", "status"),
        Index("ix_employees_division", "division"),
        Index(
            "ix_employees_name_trgm",
            text("(lower(first_name || ' ' || last_name)) gin_trgm_ops"),
            postgresql_using="gin",
        ),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    ref: Mapped[str] = mapped_column(String(16), unique=True, nullable=False, default=new_ref)
    company_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("companies.id", ondelete="RESTRICT"), nullable=False)
    department_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    emp_no: Mapped[str] = mapped_column(String(20), unique=True, nullable=False)
    first_name: Mapped[str] = mapped_column(String(100), nullable=False)
    last_name: Mapped[str] = mapped_column(String(100), nullable=False, server_default="")
    gender: Mapped[str] = mapped_column(String(10), nullable=False, server_default="")
    nationality: Mapped[str] = mapped_column(String(60), nullable=False, server_default="")
    designation: Mapped[str] = mapped_column(String(100), nullable=False, server_default="")
    category: Mapped[str] = mapped_column(String(1), nullable=False)
    joining_date: Mapped[date] = mapped_column(Date, nullable=False)
    ticket_eligible: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    mobile: Mapped[str] = mapped_column(String(30), nullable=False, server_default="")
    email: Mapped[str] = mapped_column(String(200), nullable=False, server_default="")
    status: Mapped[str] = mapped_column(String(10), nullable=False, server_default="active")
    leaving_date: Mapped[date | None] = mapped_column(Date)
    last_increment_date: Mapped[date | None] = mapped_column(Date)  # S, 2026-12-11
    # From the HR master sheet. legal_name is the full name as in the passport (first + last is often shorter).
    legal_name: Mapped[str] = mapped_column(String(200), nullable=False, server_default="")
    date_of_birth: Mapped[date | None] = mapped_column(Date)
    visa_sponsor: Mapped[str] = mapped_column(String(150), nullable=False, server_default="")
    division: Mapped[str] = mapped_column(String(40), nullable=False, server_default="")
    visa_file_number: Mapped[str] = mapped_column(String(50), nullable=False, server_default="")
    person_code: Mapped[str] = mapped_column(String(30), nullable=False, server_default="")
    # medical insurance (S, 2026-12-10)
    insurance_category: Mapped[str] = mapped_column(String(60), nullable=False, server_default="")
    insurance_number: Mapped[str] = mapped_column(String(60), nullable=False, server_default="")
    insurance_issuer: Mapped[str] = mapped_column(String(120), nullable=False, server_default="")
    # false for staff paid regularly who get no leave salary (S, 2026-12-10)
    leave_salary_eligible: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    # where the employee lives (S, 2026-12-11): a company accommodation (and room) or an outside one
    accommodation_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("accommodations.id", ondelete="SET NULL", name="fk_employees_accommodation"), index=True
    )
    accommodation_room_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("accommodation_rooms.id", ondelete="SET NULL", name="fk_employees_accommodation_room"),
        index=True,
    )
    # not used since 0063 (an employee can have several heads: employee_heads). The column stays for the moment so
    # that the version running before the update keeps working while the database is changed.
    old_head_id: Mapped[int | None] = mapped_column(
        "head_id", BigInteger, ForeignKey("employees.id", ondelete="SET NULL", name="fk_employees_head"), index=True
    )
    home_state: Mapped[str] = mapped_column(String(60), nullable=False, server_default="")
    religion: Mapped[str] = mapped_column(String(40), nullable=False, server_default="")  # private: Admin and HR only
    family: Mapped[str] = mapped_column(String(20), nullable=False, server_default="")
    food_preference: Mapped[str] = mapped_column(String(20), nullable=False, server_default="")
    marital_status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="")
    branch: Mapped[str] = mapped_column(String(60), nullable=False, server_default="")
    # the country they work in (S, 2026-12-17): UAE, KSA or QATAR (rules.COUNTRIES)
    country: Mapped[str] = mapped_column(String(10), nullable=False, server_default="UAE", index=True)
    # Bank details for salary (private: Admin and HR only). bank_iban holds the IBAN, or the salary card number
    # for people paid on an exchange house card (FAB-LULU, LuLu Exchange).
    bank_mode: Mapped[str] = mapped_column(String(20), nullable=False, server_default="")
    bank_name: Mapped[str] = mapped_column(String(100), nullable=False, server_default="")
    bank_iban: Mapped[str] = mapped_column(String(40), nullable=False, server_default="")
    bank_address: Mapped[str] = mapped_column(String(200), nullable=False, server_default="")
    # Bank account in the home country (S, 2026-12-10; private: Admin and HR only). home_bank_code is the
    # IFSC, SWIFT or routing code, whatever the bank uses.
    home_bank_account_no: Mapped[str] = mapped_column(String(40), nullable=False, server_default="")
    home_bank_holder: Mapped[str] = mapped_column(String(120), nullable=False, server_default="")
    home_bank_name: Mapped[str] = mapped_column(String(120), nullable=False, server_default="")
    home_bank_branch: Mapped[str] = mapped_column(String(200), nullable=False, server_default="")
    home_bank_code: Mapped[str] = mapped_column(String(40), nullable=False, server_default="")
    home_bank_currency: Mapped[str] = mapped_column(String(10), nullable=False, server_default="")
    # The rest of the paper "Employee Detail Form" (private: Admin and HR only).
    emergency_contact_1: Mapped[str] = mapped_column(String(60), nullable=False, server_default="")
    emergency_contact_2: Mapped[str] = mapped_column(String(60), nullable=False, server_default="")
    medical_alerts: Mapped[str] = mapped_column(String(300), nullable=False, server_default="")
    visa_type: Mapped[str] = mapped_column(String(60), nullable=False, server_default="")
    visa_issued_at: Mapped[str] = mapped_column(String(60), nullable=False, server_default="")
    home_address: Mapped[str] = mapped_column(String(300), nullable=False, server_default="")
    home_city_country: Mapped[str] = mapped_column(String(150), nullable=False, server_default="")
    documents_submitted: Mapped[str] = mapped_column(String(500), nullable=False, server_default="")
    passport_collected: Mapped[bool | None]  # S, 2026-12-25: the company has the passport; empty = not answered
    # HR planned to hand the passport out on this day (Passport released on a leave), see services/passports.py
    passport_out_on: Mapped[date | None] = mapped_column(Date)
    # [{"name", "relation", "age", "profession"}], at most 10
    dependants: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))

    company: Mapped[Company] = relationship(lazy="joined")
    department: Mapped[Department] = relationship(
        lazy="joined",
        primaryjoin="and_(Employee.department_id == Department.id, Employee.company_id == Department.company_id)",
        foreign_keys="[Employee.department_id, Employee.company_id]",
        viewonly=True,
    )
    documents: Mapped[list["EmployeeDocument"]] = relationship(
        back_populates="employee", lazy="selectin", cascade="all, delete-orphan"
    )
    accommodation: Mapped["Accommodation | None"] = relationship(lazy="joined")
    accommodation_room: Mapped["AccommodationRoom | None"] = relationship(lazy="joined")
    # the heads of department who approve this employee's leave first, all of them (S, 2026-12-24)
    heads: Mapped[list["Employee"]] = relationship(
        secondary="employee_heads",
        primaryjoin="Employee.id == employee_heads.c.employee_id",
        secondaryjoin="Employee.id == employee_heads.c.head_id",
        order_by="Employee.emp_no",
        lazy="select",
    )

    # and those who are still on a visit visa (S, 2026-12-25): they move to `heads` when made an employee
    visit_heads: Mapped[list["VisitVisa"]] = relationship(
        secondary="employee_visit_heads", order_by="VisitVisa.code", lazy="select"
    )

    @property
    def full_name(self) -> str:
        return self.legal_name or f"{self.first_name} {self.last_name}".strip()


employee_heads = Table(
    "employee_heads",
    Base.metadata,
    Column("employee_id", BigInteger, ForeignKey("employees.id", ondelete="CASCADE"), primary_key=True),
    Column("head_id", BigInteger, ForeignKey("employees.id", ondelete="CASCADE"), primary_key=True, index=True),
    CheckConstraint("employee_id <> head_id", name="ck_employee_heads_other"),
)

employee_visit_heads = Table(
    "employee_visit_heads",
    Base.metadata,
    Column("employee_id", BigInteger, ForeignKey("employees.id", ondelete="CASCADE"), primary_key=True),
    Column("visit_visa_id", BigInteger, ForeignKey("visit_visas.id", ondelete="CASCADE"), primary_key=True, index=True),
)


class EmployeeDocument(Tracked, Base):
    __tablename__ = "employee_documents"
    __table_args__ = (
        UniqueConstraint("employee_id", "doc_type", name="uq_employee_documents_type"),
        CheckConstraint(_in("doc_type", DOC_TYPES), name="ck_employee_documents_type"),
        Index("ix_employee_documents_expiry", "expiry_date"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    employee_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("employees.id", ondelete="CASCADE"), nullable=False)
    doc_type: Mapped[str] = mapped_column(String(20), nullable=False)
    doc_number: Mapped[str] = mapped_column(String(50), nullable=False, server_default="")
    expiry_date: Mapped[date] = mapped_column(Date, nullable=False)
    employee: Mapped[Employee] = relationship(back_populates="documents")


class DocumentRenewal(Base):
    __tablename__ = "document_renewals"
    __table_args__ = (CheckConstraint("new_expiry > old_expiry", name="ck_document_renewals_later"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    employee_document_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("employee_documents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    old_number: Mapped[str] = mapped_column(String(50), nullable=False, server_default="")
    new_number: Mapped[str] = mapped_column(String(50), nullable=False, server_default="")
    old_expiry: Mapped[date] = mapped_column(Date, nullable=False)
    new_expiry: Mapped[date] = mapped_column(Date, nullable=False)
    renewed_on: Mapped[date] = mapped_column(Date, nullable=False)
    renewed_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"))
    note: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    document: Mapped[EmployeeDocument] = relationship(lazy="joined")


# ---------------------------------------------------------------- leave
class LeaveType(Tracked, Base):
    __tablename__ = "leave_types"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    code: Mapped[str] = mapped_column(String(30), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(60), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))


class LeaveRequest(Tracked, Base):
    __tablename__ = "leave_requests"
    __table_args__ = (
        CheckConstraint("end_date >= start_date", name="ck_leave_requests_dates"),
        CheckConstraint("days >= 0", name="ck_leave_requests_days"),
        CheckConstraint(_in("status", LEAVE_STATUSES), name="ck_leave_requests_status"),
        Index("ix_leave_requests_employee_start", "employee_id", "start_date"),
        Index("ix_leave_requests_status", "status"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    ref: Mapped[str] = mapped_column(String(16), unique=True, nullable=False, default=new_ref)
    employee_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=False
    )
    leave_type_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("leave_types.id", ondelete="RESTRICT"), nullable=False
    )
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date | None] = mapped_column(Date)  # empty = not back yet
    days: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False, server_default="pending")
    reason: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    requested_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"))
    decided_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decision_note: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    # Company ticket for this leave: True given, False not given, None not recorded yet.
    ticket_provided: Mapped[bool | None] = mapped_column(Boolean)
    ticket_note: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    # ---- the paper leave application form (migration 0016); filled by HR, some parts after approval
    contact_home: Mapped[str] = mapped_column(String(40), nullable=False, server_default="")
    contact_alternate: Mapped[str] = mapped_column(String(40), nullable=False, server_default="")
    leave_salary_requested: Mapped[bool | None] = mapped_column(Boolean)
    travel_from: Mapped[str] = mapped_column(String(80), nullable=False, server_default="")
    travel_to: Mapped[str] = mapped_column(String(80), nullable=False, server_default="")
    supervisor_name: Mapped[str] = mapped_column(String(150), nullable=False, server_default="")
    supervisor_designation: Mapped[str] = mapped_column(String(150), nullable=False, server_default="")
    alternate_employee_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("employees.id", ondelete="SET NULL", use_alter=True, name="fk_users_employee")
    )
    # S, 2026-12-22: the alternate staff can be a visit visa person instead
    alternate_visit_visa_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("visit_visas.id", ondelete="SET NULL")
    )
    last_working_date: Mapped[date | None] = mapped_column(Date)
    rejoining_date: Mapped[date | None] = mapped_column(Date)
    liabilities_outstanding: Mapped[bool | None] = mapped_column(Boolean)
    liabilities_note: Mapped[str] = mapped_column(String(300), nullable=False, server_default="")
    departure_date: Mapped[date | None] = mapped_column(Date)
    arrival_date: Mapped[date | None] = mapped_column(Date)
    passport_released_on: Mapped[date | None] = mapped_column(Date)
    passport_collected_on: Mapped[date | None] = mapped_column(Date)

    employee: Mapped[Employee] = relationship(foreign_keys=[employee_id], lazy="joined")
    alternate: Mapped["Employee | None"] = relationship(foreign_keys=[alternate_employee_id], lazy="joined")
    alternate_visa: Mapped["VisitVisa | None"] = relationship(foreign_keys=[alternate_visit_visa_id], lazy="joined")
    leave_type: Mapped[LeaveType] = relationship(lazy="joined")
    decider: Mapped["User | None"] = relationship(foreign_keys=[decided_by], lazy="joined")
    approvals: Mapped[list["LeaveApproval"]] = relationship(
        back_populates="leave", lazy="selectin", cascade="all, delete-orphan", order_by="LeaveApproval.id"
    )
    salary_requests: Mapped[list["LeaveSalaryRequest"]] = relationship(
        back_populates="leave", lazy="selectin", order_by="LeaveSalaryRequest.id", passive_deletes=True
    )


class LeaveApproval(Base):
    """One department's decision on a leave (S, 2026-12-11): head of department, HR, Finance and Manager each
    approve. The leave is approved once every step has approved; one rejection rejects it. An employee with several
    heads of department has one row per head (head_id), and all of them approve. 'skipped': that head was on leave on
    the day the leave was requested, so their approval is not needed (S, 2026-12-24)."""

    __tablename__ = "leave_approvals"
    __table_args__ = (
        Index("ux_leave_approvals_step", "leave_id", "step", unique=True, postgresql_where=text("step <> 'hod'")),
        Index("ux_leave_approvals_head", "leave_id", "head_id", unique=True, postgresql_where=text("step = 'hod'")),
        Index(
            "ux_leave_approvals_visit_head",
            "leave_id",
            "head_visit_visa_id",
            unique=True,
            postgresql_where=text("step = 'hod'"),
        ),
        CheckConstraint("status IN ('approved', 'rejected', 'skipped')", name="ck_leave_approvals_status"),
        CheckConstraint("num_nonnulls(head_id, head_visit_visa_id) <= 1", name="ck_leave_approvals_one_head"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    leave_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("leave_requests.id", ondelete="CASCADE"), nullable=False, index=True
    )
    step: Mapped[str] = mapped_column(String(20), nullable=False)
    # step hod only: whose approval this is (the System Administrator can give it for them)
    head_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("employees.id", ondelete="SET NULL", name="fk_leave_approvals_head")
    )
    # or the head of department on a visit visa (S, 2026-12-25)
    head_visit_visa_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("visit_visas.id", ondelete="SET NULL", name="fk_leave_approvals_visit_head")
    )
    status: Mapped[str] = mapped_column(String(10), nullable=False)
    note: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    decided_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"))
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    leave: Mapped[LeaveRequest] = relationship(back_populates="approvals")
    decider: Mapped["User | None"] = relationship(lazy="joined")
    head: Mapped["Employee | None"] = relationship(lazy="select")
    visit_head: Mapped["VisitVisa | None"] = relationship(lazy="select")


class LeaveAdjustment(Tracked, Base):
    __tablename__ = "leave_adjustments"
    __table_args__ = (CheckConstraint("length(trim(reason)) > 0", name="ck_leave_adjustments_reason"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    employee_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    leave_type_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("leave_types.id", ondelete="RESTRICT"), nullable=False
    )
    days: Mapped[Decimal] = mapped_column(Numeric(6, 1), nullable=False)
    effective_date: Mapped[date] = mapped_column(Date, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    leave_type: Mapped[LeaveType] = relationship(lazy="joined")


# ---------------------------------------------------------------- air tickets
class AirTicket(Tracked, Base):
    __tablename__ = "air_tickets"
    __table_args__ = (
        Index("ix_air_tickets_employee_issued", "employee_id", "issued_on"),
        Index("ux_air_tickets_leave", "leave_id", unique=True),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    employee_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=False
    )
    issued_on: Mapped[date] = mapped_column(Date, nullable=False)
    destination: Mapped[str] = mapped_column(String(100), nullable=False, server_default="")
    note: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    issued_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"))
    # The leave this ticket was given for (set when HR marks the leave's ticket as provided).
    leave_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("leave_requests.id", ondelete="SET NULL"))


# ---------------------------------------------------------------- leave salary
class LeaveSalaryPayment(Tracked, Base):
    """Leave salary paid to an employee for a period (usually 12 or 24 months). For someone who left
    before the app (only on the cancelled visa list) it belongs to their cancelled visa record instead."""

    __tablename__ = "leave_salary_payments"
    __table_args__ = (
        CheckConstraint("period_to >= period_from", name="ck_leave_salary_payments_period"),
        CheckConstraint("(period_from IS NULL) = (period_to IS NULL)", name="ck_leave_salary_payments_period_both"),
        CheckConstraint(
            "employee_id IS NOT NULL OR cancellation_id IS NOT NULL", name="ck_leave_salary_payments_person"
        ),
        Index("ix_leave_salary_payments_employee_period", "employee_id", "period_to"),
        Index("ix_leave_salary_payments_cancellation", "cancellation_id"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    employee_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("employees.id", ondelete="RESTRICT"))
    cancellation_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("cancellations.id", ondelete="CASCADE"))
    # both empty when the months are not known (only the paid date is on record)
    period_from: Mapped[date | None] = mapped_column(Date)
    period_to: Mapped[date | None] = mapped_column(Date)
    # empty when the paid date is not known (S, 2026-12-10)
    paid_on: Mapped[date | None] = mapped_column(Date)
    voucher: Mapped[str] = mapped_column(String(100), nullable=False, server_default="")
    note: Mapped[str] = mapped_column(Text, nullable=False, server_default="")


class LeaveSalaryRequest(Tracked, Base):
    """Someone asked for a leave salary (S, 2026-12-26): HR, or a leave form that says Yes. Finance approves or rejects
    it and then fills in the payment. 'closed': withdrawn, or its leave was rejected or cancelled before it was paid."""

    __tablename__ = "leave_salary_requests"
    __table_args__ = (
        CheckConstraint("source IN ('leave', 'hr')", name="ck_leave_salary_requests_source"),
        CheckConstraint(
            "status IN ('waiting', 'approved', 'rejected', 'paid', 'closed')", name="ck_leave_salary_requests_status"
        ),
        Index("ix_leave_salary_requests_employee", "employee_id"),
        Index("ix_leave_salary_requests_leave", "leave_id"),
        Index("ix_leave_salary_requests_payment", "payment_id"),
        # one open request per person
        Index(
            "ux_leave_salary_requests_open",
            "employee_id",
            unique=True,
            postgresql_where=text("status IN ('waiting', 'approved')"),
        ),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    employee_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=False
    )
    source: Mapped[str] = mapped_column(String(10), nullable=False)
    leave_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("leave_requests.id", ondelete="SET NULL"))
    status: Mapped[str] = mapped_column(String(10), nullable=False, server_default="waiting")
    note: Mapped[str] = mapped_column(Text, nullable=False, server_default="")  # from HR to Finance
    decided_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decision_note: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    closed_note: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    payment_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("leave_salary_payments.id", ondelete="SET NULL")
    )

    employee: Mapped[Employee] = relationship(lazy="joined")
    leave: Mapped[LeaveRequest | None] = relationship(back_populates="salary_requests", lazy="joined")
    payment: Mapped[LeaveSalaryPayment | None] = relationship(lazy="joined")
    decider: Mapped["User | None"] = relationship(foreign_keys=[decided_by], lazy="joined")
    asker: Mapped["User | None"] = relationship(foreign_keys="LeaveSalaryRequest.created_by", lazy="joined")


# ---------------------------------------------------------------- users and permissions
class Role(Timestamps, Base):
    __tablename__ = "roles"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    key: Mapped[str] = mapped_column(String(50), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    is_system: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    permissions: Mapped[list["Permission"]] = relationship(
        secondary="role_permissions", lazy="selectin", order_by="Permission.id"
    )
    # S, 2026-12-22: the asset types this role works with; empty = every type
    asset_categories: Mapped[list["AssetCategory"]] = relationship(
        secondary="role_asset_categories", lazy="selectin", order_by="AssetCategory.id"
    )


class Permission(Base):
    __tablename__ = "permissions"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    key: Mapped[str] = mapped_column(String(60), unique=True, nullable=False)
    label: Mapped[str] = mapped_column(String(200), nullable=False)
    group_name: Mapped[str] = mapped_column(String(60), nullable=False)


class RolePermission(Base):
    __tablename__ = "role_permissions"
    role_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("roles.id", ondelete="CASCADE"), primary_key=True)
    permission_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("permissions.id", ondelete="CASCADE"), primary_key=True
    )


class User(Timestamps, Base):
    __tablename__ = "users"
    __table_args__ = (
        Index("ux_users_employee", "employee_id", unique=True),
        Index("ux_users_visit_visa", "visit_visa_id", unique=True),
        CheckConstraint(
            "leave_approval IS NULL OR leave_approval IN ('manager', 'hr', 'finance')", name="ck_users_leave_approval"
        ),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    username: Mapped[str] = mapped_column(CITEXT, unique=True, nullable=False)
    full_name: Mapped[str] = mapped_column(String(150), nullable=False)
    email: Mapped[str | None] = mapped_column(CITEXT, unique=True)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    role_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("roles.id", ondelete="RESTRICT"), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failed_logins: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # the user's own settings: {"theme": "light"|"dark", "companyId": int|None, "division": str|None}
    preferences: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    # the employee this login belongs to (Employee role: sees only this employee's details and assets)
    employee_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("employees.id", ondelete="SET NULL"))
    # S, 2026-12-22: or the visit visa person it belongs to (username = their SPV code)
    visit_visa_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("visit_visas.id", ondelete="SET NULL"))
    # which leave approval this person gives (S, 2026-12-11): manager | hr | finance, or none. Set on the Users page,
    # apart from the role, which only says what the person can see and change.
    leave_approval: Mapped[str | None] = mapped_column(String(20))
    # S, 2026-12-24: the owners approve in the app but get no email when a leave waits for them
    leave_emails: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    # S, 2026-12-23: the divisions this person sees (Sanket: PLASTIC, Paul: SIGN); empty = every division
    divisions: Mapped[list[str]] = mapped_column(
        ARRAY(String(40)), nullable=False, default=list, server_default=text("'{}'::varchar[]")
    )
    avatar_key: Mapped[str | None] = mapped_column(String(200))  # profile picture in storage (S, 2026-12-12)
    # the password made for a new login (or set by the administrator), encrypted, until the person changes it, so
    # "Send login details" can email it (S, 2026-12-18); when that email last went out
    initial_password: Mapped[str | None] = mapped_column(Text)
    login_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # S, 2026-12-21: a password made by the app or the administrator must be changed at the first sign-in
    must_change_password: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    # the System Administrator assigned the role (logins made by the import command start unchecked); login
    # details are emailed only once it is checked
    role_checked: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    tour_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # the welcome tour
    role: Mapped[Role] = relationship(lazy="joined")
    employee: Mapped["Employee | None"] = relationship(lazy="joined", foreign_keys=[employee_id])
    visit_visa: Mapped["VisitVisa | None"] = relationship(lazy="joined", foreign_keys=[visit_visa_id])
    companies: Mapped[list[Company]] = relationship(
        secondary="user_company_access", lazy="selectin", order_by="Company.id"
    )


class UserCompanyAccess(Base):
    __tablename__ = "user_company_access"
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    company_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("companies.id", ondelete="CASCADE"), primary_key=True
    )


class PasswordReset(Base):
    """A one-time password reset link (S, 2026-12-18): valid for 10 minutes; only a hash of the token is kept."""

    __tablename__ = "password_resets"
    __table_args__ = (Index("ix_password_resets_user", "user_id"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    requested_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"))


class RefreshToken(Base):
    __tablename__ = "refresh_tokens"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    user_agent: Mapped[str] = mapped_column(String(300), nullable=False, server_default="")


# ---------------------------------------------------------------- rules, audit, reminders
class RuleSet(Base):
    __tablename__ = "rule_sets"
    __table_args__ = (Index("uq_rule_sets_company_version", text("coalesce(company_id, 0)"), "version", unique=True),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    company_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("companies.id", ondelete="CASCADE"))
    config: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    created_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"))


class AuditLog(Base):
    __tablename__ = "audit_log"
    __table_args__ = (
        Index("ix_audit_log_entity", "entity", "entity_id"),
        Index("ix_audit_log_at", "at"),
        Index("ix_audit_log_action", "action"),
        Index("ix_audit_log_area", "area"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    user_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"), index=True)
    action: Mapped[str] = mapped_column(String(30), nullable=False)
    entity: Mapped[str] = mapped_column(String(40), nullable=False)
    entity_id: Mapped[int | None] = mapped_column(BigInteger)
    company_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("companies.id", ondelete="SET NULL"))
    before: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    after: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    ip: Mapped[str] = mapped_column(String(64), nullable=False, server_default="")
    # who did it, as typed at the time (kept when the login is deleted; the name tried for a failed sign-in)
    actor: Mapped[str] = mapped_column(String(100), nullable=False, server_default="")
    # what it was about, in words: "SPE001 Sajith Kumar", "Annual leave of SPE001 ..., 01 Jan 2027 - 10 Jan 2027"
    label: Mapped[str] = mapped_column(String(300), nullable=False, server_default="")
    # the part of the app, for grouping: Sign-in, Employees, Leaves, ... (see app.services.audit.area_of)
    area: Mapped[str] = mapped_column(String(40), nullable=False, server_default="")


class ReminderLog(Base):
    __tablename__ = "reminder_log"
    __table_args__ = (UniqueConstraint("user_id", "kind", "channel", "sent_on", name="uq_reminder_log_once_a_day"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    channel: Mapped[str] = mapped_column(String(20), nullable=False, server_default="in_app")
    sent_on: Mapped[date] = mapped_column(Date, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


# ---------------------------------------------------------------- visit visas and cancelled visas
VISIT_VISA_STATUSES = ("visit_visa", "old_company_visa")
VISIT_STAGES = ("open", "e_visa", "converted", "cancelled")
VISIT_ACTIVE = ("open", "e_visa")  # still here, not an employee yet: on a visit visa, or the E-Visa in process
CANCEL_SOURCES = ("visit_visa", "employee")


class VisitVisa(Tracked, Base):
    """A person who has arrived on a visit visa and is not an employee yet (SPV codes).
    'stage' moves from open to e_visa (S, 2026-12-23: the employment visa is in process and the real employee ID
    is given) to converted (made an employee), or to cancelled (moved to the cancelled list)."""

    __tablename__ = "visit_visas"
    __table_args__ = (
        CheckConstraint(_in("visa_status", VISIT_VISA_STATUSES), name="ck_visit_visas_visa_status"),
        CheckConstraint(_in("stage", VISIT_STAGES), name="ck_visit_visas_stage"),
        Index("ix_visit_visas_stage", "stage"),
        Index(
            "uq_visit_visas_evisa_emp_no", text("lower(emp_no)"), unique=True, postgresql_where=text("stage = 'e_visa'")
        ),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    ref: Mapped[str] = mapped_column(String(16), unique=True, nullable=False, default=new_ref)
    code: Mapped[str] = mapped_column(String(20), unique=True, nullable=False)
    full_name: Mapped[str] = mapped_column(String(200), nullable=False)
    nationality: Mapped[str] = mapped_column(String(60), nullable=False, server_default="")
    home_state: Mapped[str] = mapped_column(String(60), nullable=False, server_default="")
    passport_number: Mapped[str] = mapped_column(String(50), nullable=False, server_default="")
    mobile: Mapped[str] = mapped_column(String(30), nullable=False, server_default="")
    visa_in_date: Mapped[date | None] = mapped_column(Date)
    visa_expiry_date: Mapped[date | None] = mapped_column(Date)
    visa_status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="visit_visa")
    company: Mapped[str] = mapped_column(String(100), nullable=False, server_default="")  # actual company name
    division: Mapped[str] = mapped_column(String(40), nullable=False, server_default="")  # S, 2026-12-23
    department: Mapped[str] = mapped_column(String(100), nullable=False, server_default="")
    designation: Mapped[str] = mapped_column(String(100), nullable=False, server_default="")
    joining_date: Mapped[date | None] = mapped_column(Date)
    family: Mapped[str] = mapped_column(String(20), nullable=False, server_default="")
    comments: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    stage: Mapped[str] = mapped_column(String(10), nullable=False, server_default="open")
    # S, 2026-12-23: given when the person moves to E-Visa; copied to the employee when they are made one
    emp_no: Mapped[str] = mapped_column(String(20), nullable=False, server_default="")
    category: Mapped[str] = mapped_column(String(1), nullable=False, server_default="")
    country: Mapped[str] = mapped_column(String(10), nullable=False, server_default="UAE")
    evisa_on: Mapped[date | None] = mapped_column(Date)
    employee_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("employees.id", ondelete="SET NULL"))
    # The paper "Employee Detail Form" filled when the person joins (null = not filled yet). Copied to the
    # employee when they are made an employee.
    joining_form: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # where the person stays before joining (S, 2026-12-14, accommodation sheet); moves to the employee on convert
    accommodation_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("accommodations.id", ondelete="SET NULL", name="fk_visit_visas_accommodation")
    )
    accommodation_room_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("accommodation_rooms.id", ondelete="SET NULL", name="fk_visit_visas_accommodation_room"),
    )
    accommodation: Mapped["Accommodation | None"] = relationship(lazy="joined")
    accommodation_room: Mapped["AccommodationRoom | None"] = relationship(lazy="joined")
    # S, 2026-12-16: the cancel form, kept while the person's assets wait to be handed back (null = not waiting).
    # When the last hand-back is approved, the visa moves to cancelled visas with these details.
    cancel_waiting: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))


class Cancellation(Tracked, Base):
    """A cancelled visa: a former employee or a visit visa person who did not join.
    The person's details are copied in when the visa is cancelled, so the record stays as it was."""

    __tablename__ = "cancellations"
    __table_args__ = (
        CheckConstraint(_in("source", CANCEL_SOURCES), name="ck_cancellations_source"),
        Index("ix_cancellations_emp_code", "emp_code"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    source: Mapped[str] = mapped_column(String(12), nullable=False)
    employee_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("employees.id", ondelete="SET NULL"))
    visit_visa_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("visit_visas.id", ondelete="SET NULL"))
    emp_code: Mapped[str] = mapped_column(String(20), nullable=False, server_default="")
    full_name: Mapped[str] = mapped_column(String(200), nullable=False)
    date_of_birth: Mapped[date | None] = mapped_column(Date)
    gender: Mapped[str] = mapped_column(String(10), nullable=False, server_default="")
    marital_status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="")
    nationality: Mapped[str] = mapped_column(String(60), nullable=False, server_default="")
    home_state: Mapped[str] = mapped_column(String(60), nullable=False, server_default="")
    joining_date: Mapped[date | None] = mapped_column(Date)
    company: Mapped[str] = mapped_column(String(100), nullable=False, server_default="")
    department: Mapped[str] = mapped_column(String(100), nullable=False, server_default="")
    designation: Mapped[str] = mapped_column(String(100), nullable=False, server_default="")
    category: Mapped[str] = mapped_column(String(1), nullable=False, server_default="")
    branch: Mapped[str] = mapped_column(String(60), nullable=False, server_default="")
    visa_issuance_emirates: Mapped[str] = mapped_column(String(60), nullable=False, server_default="")
    work_emirates: Mapped[str] = mapped_column(String(60), nullable=False, server_default="")
    salary_bracket: Mapped[str] = mapped_column(String(30), nullable=False, server_default="")
    passport_number: Mapped[str] = mapped_column(String(50), nullable=False, server_default="")
    passport_expiry: Mapped[date | None] = mapped_column(Date)
    emirates_id_number: Mapped[str] = mapped_column(String(50), nullable=False, server_default="")
    emirates_id_expiry: Mapped[date | None] = mapped_column(Date)
    visa_number: Mapped[str] = mapped_column(String(50), nullable=False, server_default="")
    visa_file_number: Mapped[str] = mapped_column(String(50), nullable=False, server_default="")
    visa_sponsor: Mapped[str] = mapped_column(String(150), nullable=False, server_default="")
    visa_expiry: Mapped[date | None] = mapped_column(Date)
    work_permit_expiry: Mapped[date | None] = mapped_column(Date)
    person_code: Mapped[str] = mapped_column(String(30), nullable=False, server_default="")
    card_number: Mapped[str] = mapped_column(String(30), nullable=False, server_default="")
    mobile: Mapped[str] = mapped_column(String(30), nullable=False, server_default="")
    # visit visa details, for people cancelled from the visit visa list
    visa_in_date: Mapped[date | None] = mapped_column(Date)
    visa_status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="")
    family: Mapped[str] = mapped_column(String(20), nullable=False, server_default="")
    last_working_day: Mapped[date | None] = mapped_column(Date)
    residence_cancel_date: Mapped[date | None] = mapped_column(Date)
    comments: Mapped[str] = mapped_column(Text, nullable=False, server_default="")


# ---------------------------------------------------------------- assets (S, 2026-12-10)
ASSET_KINDS = ("item", "stock")
ASSET_STATUSES = ("free", "assigned", "returned", "retired")
ASSET_MOVES = ("added", "assigned", "returned", "transferred", "retired", "stock")
ASSET_MOVE_STATUSES = ("done", "pending", "approved", "rejected")


class AssetCategory(Tracked, Base):
    """A kind of asset (Laptop, Car, ...). 'fields' lists the details kept for it:
    [{key, label, type: text|number|date, required, alert}]; alert = warn before that date passes.
    'item' assets each have their own ID; 'stock' (keyboard and mouse) only counts what is left in the store,
    and an asset row is made each time one is given to an employee."""

    __tablename__ = "asset_categories"
    __table_args__ = (CheckConstraint(_in("kind", ASSET_KINDS), name="ck_asset_categories_kind"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    name: Mapped[str] = mapped_column(String(60), unique=True, nullable=False)
    code: Mapped[str] = mapped_column(String(10), unique=True, nullable=False)  # ID prefix, e.g. LAP
    kind: Mapped[str] = mapped_column(String(10), nullable=False, server_default="item")
    fields: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    stock_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    # photos taken at each hand-over [{key, label}] and documents kept on the asset (S, 2026-12-12)
    photo_slots: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    doc_slots: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    extra_photos: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")  # more photos allowed
    # S, 2026-12-15: the field the category's list is grouped by (number plates: the company), "" = no groups
    group_field: Mapped[str] = mapped_column(String(60), nullable=False, server_default="")
    # the roles whose people approve hand-backs and transfers of this category (S, 2026-12-11: roles, not people;
    # several allowed; only the System Administrator sets them). None = anyone whose role has assets.approve.
    approver_roles: Mapped[list["Role"]] = relationship(
        secondary="asset_category_approvers", lazy="selectin", order_by="Role.name"
    )


class RoleAssetCategory(Base):
    """S, 2026-12-22: a role limited to some asset types (the IT person: laptops, mobiles...). None = all."""

    __tablename__ = "role_asset_categories"
    role_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("roles.id", ondelete="CASCADE"), primary_key=True)
    category_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("asset_categories.id", ondelete="CASCADE"), primary_key=True
    )


class AssetCategoryApprover(Base):
    __tablename__ = "asset_category_approvers"
    category_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("asset_categories.id", ondelete="CASCADE"), primary_key=True
    )
    role_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("roles.id", ondelete="CASCADE"), primary_key=True)


class Asset(Tracked, Base):
    __tablename__ = "assets"
    __table_args__ = (
        CheckConstraint(_in("status", ASSET_STATUSES), name="ck_assets_status"),
        CheckConstraint(
            "(status = 'assigned') = (employee_id IS NOT NULL OR visit_visa_id IS NOT NULL OR holder_name <> '')",
            name="ck_assets_holder",
        ),
        CheckConstraint(
            "num_nonnulls(employee_id, visit_visa_id, NULLIF(holder_name, '')) <= 1", name="ck_assets_one_holder"
        ),
        Index("ix_assets_category", "category_id"),
        Index("ix_assets_employee", "employee_id"),
        Index("ix_assets_visit_visa", "visit_visa_id"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    ref: Mapped[str] = mapped_column(String(16), unique=True, nullable=False, default=new_ref)
    category_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("asset_categories.id", ondelete="RESTRICT"), nullable=False
    )
    code: Mapped[str] = mapped_column(String(40), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(150), nullable=False, server_default="")
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    status: Mapped[str] = mapped_column(String(10), nullable=False, server_default="free")
    employee_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("employees.id", ondelete="RESTRICT"))
    # a visit visa person who has it (S, 2026-12-16); moves to the employee when they are made an employee
    visit_visa_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("visit_visas.id", ondelete="RESTRICT", name="fk_assets_visit_visa")
    )
    # allocated to someone who is not an employee, e.g. "Self (personal, private): Sachin Gadoya"
    holder_name: Mapped[str] = mapped_column(String(120), nullable=False, server_default="")
    assigned_on: Mapped[date | None] = mapped_column(Date)
    notes: Mapped[str] = mapped_column(Text, nullable=False, server_default="")


class AssetMovement(Tracked, Base):
    """History of an asset. Giving a free asset, adding and retiring are 'done' at once; a return or a transfer
    is 'pending' until a manager approves (then it is applied) or rejects it."""

    __tablename__ = "asset_movements"
    __table_args__ = (
        CheckConstraint(_in("kind", ASSET_MOVES), name="ck_asset_movements_kind"),
        CheckConstraint(_in("status", ASSET_MOVE_STATUSES), name="ck_asset_movements_status"),
        Index("ix_asset_movements_asset", "asset_id"),
        Index("ix_asset_movements_status", "status"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    asset_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("assets.id", ondelete="CASCADE"))
    category_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("asset_categories.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(15), nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False, server_default="done")
    from_employee_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("employees.id", ondelete="SET NULL"))
    to_employee_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("employees.id", ondelete="SET NULL"))
    from_visit_visa_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("visit_visas.id", ondelete="SET NULL", name="fk_asset_movements_from_visit_visa_id")
    )
    to_visit_visa_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("visit_visas.id", ondelete="SET NULL", name="fk_asset_movements_to_visit_visa_id")
    )
    on_date: Mapped[date] = mapped_column(Date, nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")  # stock changes only
    note: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    condition: Mapped[str | None] = mapped_column(String(60))  # at a hand-over (S, 2026-12-12)
    decided_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decision_note: Mapped[str] = mapped_column(Text, nullable=False, server_default="")


class AssetFile(Base):
    """A photo taken at a hand-over (movement_id set once the hand-over is asked for) or a document kept on the
    asset (a car's Mulkiya, insurance: the newest per slot is current, older ones are kept)."""

    __tablename__ = "asset_files"
    __table_args__ = (
        CheckConstraint("kind IN ('photo', 'document')", name="ck_asset_files_kind"),
        CheckConstraint("status IN ('uploading', 'ready', 'removed')", name="ck_asset_files_status"),
        Index("ix_asset_files_asset", "asset_id", "kind"),
        Index("ix_asset_files_movement", "movement_id"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    asset_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("assets.id", ondelete="CASCADE"), nullable=False)
    movement_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("asset_movements.id", ondelete="SET NULL"))
    kind: Mapped[str] = mapped_column(String(10), nullable=False)
    slot: Mapped[str] = mapped_column(String(60), nullable=False)
    slot_label: Mapped[str] = mapped_column(String(60), nullable=False, server_default="")
    is_current: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    storage_key: Mapped[str] = mapped_column(String(200), unique=True, nullable=False)
    preview_key: Mapped[str | None] = mapped_column(String(200))
    original_name: Mapped[str] = mapped_column(String(255), nullable=False, server_default="")
    content_type: Mapped[str] = mapped_column(String(100), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False, server_default="uploading")
    # documents tied to the asset's fields: the number and dates entered with this copy
    doc_number: Mapped[str] = mapped_column(String(60), nullable=False, server_default="")
    start_date: Mapped[date | None] = mapped_column(Date)
    expiry_date: Mapped[date | None] = mapped_column(Date)
    note: Mapped[str] = mapped_column(Text, nullable=False, server_default="")  # optional, with a document
    uploaded_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


# ---------------------------------------------------------------- accommodation (S, 2026-12-11)
ACCOMMODATION_KINDS = ("company", "outside")


class Accommodation(Tracked, Base):
    """Where employees live. "company": a company accommodation (a place with rooms of usually 4 to 6 beds).
    "outside": an outside flat or villa with its address, contact number and tenancy contract (end date to renew)."""

    __tablename__ = "accommodations"
    __table_args__ = (
        CheckConstraint(_in("kind", ACCOMMODATION_KINDS), name="ck_accommodations_kind"),
        CheckConstraint("beds IS NULL OR beds > 0", name="ck_accommodations_beds"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    kind: Mapped[str] = mapped_column(String(10), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)  # e.g. "Sajja labour camp", "Al Nahda flat"
    building: Mapped[str] = mapped_column(String(120), nullable=False, server_default="")
    flat_no: Mapped[str] = mapped_column(String(40), nullable=False, server_default="")
    street: Mapped[str] = mapped_column(String(120), nullable=False, server_default="")
    area: Mapped[str] = mapped_column(String(120), nullable=False, server_default="")
    city: Mapped[str] = mapped_column(String(60), nullable=False, server_default="")  # emirate / city
    map_link: Mapped[str] = mapped_column(String(500), nullable=False, server_default="")
    contact_no: Mapped[str] = mapped_column(String(60), nullable=False, server_default="")
    contract_no: Mapped[str] = mapped_column(String(60), nullable=False, server_default="")
    tenancy_start: Mapped[date | None] = mapped_column(Date)
    tenancy_end: Mapped[date | None] = mapped_column(Date)
    notes: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    # beds of a place kept without rooms (an outside flat); a place with rooms counts its rooms' beds
    beds: Mapped[int | None] = mapped_column(Integer)
    # S, 2026-12-14: the landlord (cheque name) and the place's in-charge are fields, not notes
    landlord: Mapped[str] = mapped_column(String(200), nullable=False, server_default="")
    in_charge: Mapped[str] = mapped_column(String(120), nullable=False, server_default="")
    in_charge_phone: Mapped[str] = mapped_column(String(40), nullable=False, server_default="")
    # S, 2026-12-15: a closed place (flat given back) is kept as history; its people moved to moved_to
    closed_on: Mapped[date | None] = mapped_column(Date)
    closed_note: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    moved_to_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("accommodations.id", ondelete="SET NULL", name="fk_accommodations_moved_to")
    )
    rooms: Mapped[list["AccommodationRoom"]] = relationship(
        back_populates="accommodation",
        lazy="selectin",
        cascade="all, delete-orphan",
        order_by="AccommodationRoom.room_no",
    )


class License(Tracked, Base):
    """A trade license of one of the group's companies or branches (S, 2026-12-14), with the documents kept with
    it (establishment card, Ejari, insurance, ISO ...). kind 'card' is a person's card kept on the same list
    (customs card, PRO card); holder is that person."""

    __tablename__ = "licenses"
    __table_args__ = (CheckConstraint("kind IN ('license', 'card')", name="ck_licenses_kind"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    ref: Mapped[str] = mapped_column(String(16), unique=True, nullable=False, default=new_ref)
    name: Mapped[str] = mapped_column(String(150), unique=True, nullable=False)
    kind: Mapped[str] = mapped_column(String(10), nullable=False, server_default="license")
    holder: Mapped[str] = mapped_column(String(150), nullable=False, server_default="")
    position: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    note: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    documents: Mapped[list["LicenseDocument"]] = relationship(
        back_populates="license", cascade="all, delete-orphan", order_by="LicenseDocument.position"
    )


class LicenseDocument(Tracked, Base):
    """One document of a license (the license itself, establishment card, Ejari ...) with its expiry date.
    The expiry date changes only with a new copy once a copy is uploaded (renewal)."""

    __tablename__ = "license_documents"
    __table_args__ = (
        UniqueConstraint("license_id", "name", name="uq_license_documents_name"),
        Index("ix_license_documents_expiry", "expiry_date"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    license_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("licenses.id", ondelete="CASCADE"), nullable=False)
    name: Mapped[str] = mapped_column(String(150), nullable=False)
    expiry_date: Mapped[date | None] = mapped_column(Date)
    position: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    note: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    license: Mapped[License] = relationship(back_populates="documents")


class LicenseFile(Base):
    """A copy of a license document with the expiry date entered with it. The newest is current; older ones are
    kept (renewals)."""

    __tablename__ = "license_files"
    __table_args__ = (
        CheckConstraint("status IN ('uploading', 'ready')", name="ck_license_files_status"),
        Index("ix_license_files_document", "document_id"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    document_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("license_documents.id", ondelete="CASCADE"), nullable=False
    )
    is_current: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    expiry_date: Mapped[date | None] = mapped_column(Date)
    storage_key: Mapped[str] = mapped_column(String(200), unique=True, nullable=False)
    preview_key: Mapped[str | None] = mapped_column(String(200))
    original_name: Mapped[str] = mapped_column(String(255), nullable=False, server_default="")
    content_type: Mapped[str] = mapped_column(String(100), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False, server_default="uploading")
    uploaded_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    note: Mapped[str] = mapped_column(Text, nullable=False, server_default="")


class LicenseExtraFile(Base):
    """Up to 3 more documents kept with a copy of a license document (S, 2026-12-14), besides the main copy.
    Added with the upload or renewal, or later to the current copy; older copies keep theirs."""

    __tablename__ = "license_extra_files"
    __table_args__ = (
        CheckConstraint("status IN ('uploading', 'ready')", name="ck_license_extra_files_status"),
        Index("ix_license_extra_files_file", "file_id"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    file_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("license_files.id", ondelete="CASCADE"), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(200), unique=True, nullable=False)
    preview_key: Mapped[str | None] = mapped_column(String(200))
    original_name: Mapped[str] = mapped_column(String(255), nullable=False, server_default="")
    content_type: Mapped[str] = mapped_column(String(100), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False, server_default="uploading")
    uploaded_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class EmployeeIncrement(Base):
    """A salary increment of an employee (S, 2026-12-14): its date, a note and 1 to 3 documents. Recorded by HR,
    Manager or Finance from the employee page. 'uploading' until its documents have arrived. The newest date
    is the employee's last_increment_date."""

    __tablename__ = "employee_increments"
    __table_args__ = (
        CheckConstraint("status IN ('uploading', 'ready')", name="ck_employee_increments_status"),
        Index("ix_employee_increments_employee", "employee_id"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    employee_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("employees.id", ondelete="CASCADE"), nullable=False)
    increment_date: Mapped[date] = mapped_column(Date, nullable=False)
    note: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    status: Mapped[str] = mapped_column(String(10), nullable=False, server_default="uploading")
    created_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    files: Mapped[list["IncrementFile"]] = relationship(
        back_populates="increment", cascade="all, delete-orphan", order_by="IncrementFile.position"
    )


class IncrementFile(Base):
    """One of the (up to 3) documents of an increment."""

    __tablename__ = "increment_files"
    __table_args__ = (
        CheckConstraint("position BETWEEN 1 AND 3", name="ck_increment_files_position"),
        UniqueConstraint("increment_id", "position", name="uq_increment_files_position"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    increment_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("employee_increments.id", ondelete="CASCADE"), nullable=False
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    storage_key: Mapped[str] = mapped_column(String(200), unique=True, nullable=False)
    preview_key: Mapped[str | None] = mapped_column(String(200))
    original_name: Mapped[str] = mapped_column(String(255), nullable=False, server_default="")
    content_type: Mapped[str] = mapped_column(String(100), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    increment: Mapped[EmployeeIncrement] = relationship(back_populates="files")


class TenancyFile(Base):
    """An outside accommodation's tenancy contract (S, 2026-12-12), with the dates entered with it. The newest is
    current; older ones are kept."""

    __tablename__ = "tenancy_files"
    __table_args__ = (
        CheckConstraint("status IN ('uploading', 'ready', 'removed')", name="ck_tenancy_files_status"),
        Index("ix_tenancy_files_accommodation", "accommodation_id"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    accommodation_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("accommodations.id", ondelete="CASCADE"), nullable=False
    )
    is_current: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    contract_no: Mapped[str] = mapped_column(String(60), nullable=False, server_default="")
    tenancy_start: Mapped[date | None] = mapped_column(Date)
    tenancy_end: Mapped[date] = mapped_column(Date, nullable=False)
    storage_key: Mapped[str] = mapped_column(String(200), unique=True, nullable=False)
    preview_key: Mapped[str | None] = mapped_column(String(200))
    original_name: Mapped[str] = mapped_column(String(255), nullable=False, server_default="")
    content_type: Mapped[str] = mapped_column(String(100), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False, server_default="uploading")
    uploaded_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class AccommodationRoom(Tracked, Base):
    __tablename__ = "accommodation_rooms"
    __table_args__ = (
        UniqueConstraint("accommodation_id", "room_no", name="uq_accommodation_rooms_no"),
        CheckConstraint("beds IS NULL OR beds > 0", name="ck_accommodation_rooms_beds"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    accommodation_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("accommodations.id", ondelete="CASCADE"), nullable=False
    )
    room_no: Mapped[str] = mapped_column(String(30), nullable=False)
    beds: Mapped[int | None] = mapped_column(Integer)  # S will give the beds per room later
    in_charge: Mapped[str] = mapped_column(String(120), nullable=False, server_default="")  # room in-charge
    in_charge_phone: Mapped[str] = mapped_column(String(40), nullable=False, server_default="")  # WhatsApp
    # S, 2026-12-16: a name (Kitchen, Guest room), a note (e.g. who has a single bed), and GAMA rooms whose beds
    # are not counted (only our few people there are tracked)
    label: Mapped[str] = mapped_column(String(40), nullable=False, server_default="")
    notes: Mapped[str] = mapped_column(String(300), nullable=False, server_default="")
    count_beds: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    accommodation: Mapped[Accommodation] = relationship(back_populates="rooms")


class AccommodationOther(Tracked, Base):
    """Someone living in an accommodation who is not in the app (S, 2026-12-14: guests, GAMA staff, people not
    on the HR master), kept by name so the bed counts are right."""

    __tablename__ = "accommodation_others"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    accommodation_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("accommodations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    room_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("accommodation_rooms.id", ondelete="SET NULL"))
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    note: Mapped[str] = mapped_column(String(200), nullable=False, server_default="")


# ---------------------------------------------------------------- uploaded documents (S, 2026-12-12)
FILE_STATUSES = ("uploading", "ready", "removed")
# why a file was uploaded (S, 2026-12-12): the first copy, a renewal (new dates, maybe a new number), or a correction
# (the file in its place was the wrong one)
FILE_REASONS = ("new", "renewal", "correction")


class FileType(Tracked, Base):
    """A document kept in a person's folder (Passport Front, Photo, ...). for_employee / for_visit_visa say which
    folder lists it; 'required' ones count as missing until uploaded; 'multiple' types hold several files
    (certificates, family) instead of one current file with older versions. linked_doc copies the number and
    expiry into the passport / ID record that drives the expiry reminders."""

    __tablename__ = "file_types"
    __table_args__ = (
        CheckConstraint(f"linked_doc IS NULL OR {_in('linked_doc', DOC_TYPES)}", name="ck_file_types_linked_doc"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    code: Mapped[str] = mapped_column(String(20), unique=True, nullable=False)  # used in file names
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    for_employee: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    for_visit_visa: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    required: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    multiple: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    has_number: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    has_expiry: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    is_private: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    linked_doc: Mapped[str | None] = mapped_column(String(20))
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))


class StoredFile(Base):
    """One uploaded file. The file itself is in the storage bucket under storage_key, which never changes; the
    name people see is built from the naming pattern when the file is opened. A new upload of a single-file type
    makes the previous one an older version (is_current false); nothing is overwritten. A visit visa person's
    files get employee_id too when they are made an employee."""

    __tablename__ = "stored_files"
    __table_args__ = (
        CheckConstraint(_in("status", FILE_STATUSES), name="ck_stored_files_status"),
        CheckConstraint("employee_id IS NOT NULL OR visit_visa_id IS NOT NULL", name="ck_stored_files_owner"),
        CheckConstraint(_in("reason", FILE_REASONS), name="ck_stored_files_reason"),
        Index("ix_stored_files_employee", "employee_id", "file_type_id"),
        Index("ix_stored_files_visit_visa", "visit_visa_id", "file_type_id"),
        Index("ix_stored_files_expiry", "expiry_date"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    file_type_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("file_types.id", ondelete="RESTRICT"), nullable=False
    )
    employee_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("employees.id", ondelete="CASCADE"))
    visit_visa_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("visit_visas.id", ondelete="SET NULL"))
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    is_current: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    replaces_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("stored_files.id", ondelete="SET NULL"))
    doc_number: Mapped[str] = mapped_column(String(50), nullable=False, server_default="")
    issue_date: Mapped[date | None] = mapped_column(Date)
    expiry_date: Mapped[date | None] = mapped_column(Date)
    note: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    reason: Mapped[str] = mapped_column(String(12), nullable=False, server_default="new")
    renewed_on: Mapped[date | None] = mapped_column(Date)
    storage_key: Mapped[str] = mapped_column(String(200), unique=True, nullable=False)
    preview_key: Mapped[str | None] = mapped_column(String(200))
    original_name: Mapped[str] = mapped_column(String(255), nullable=False, server_default="")
    content_type: Mapped[str] = mapped_column(String(100), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False, server_default="uploading")
    uploaded_on: Mapped[date] = mapped_column(Date, nullable=False)
    uploaded_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    removed_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"))
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    remove_note: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    file_type: Mapped[FileType] = relationship(lazy="joined")


class AppSetting(Base):
    """Small settings kept in the database (the file naming patterns)."""

    __tablename__ = "app_settings"
    key: Mapped[str] = mapped_column(String(60), primary_key=True)
    value: Mapped[Any] = mapped_column(JSONB, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    updated_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"))


EMAIL_STATUSES = ("waiting", "sent", "failed", "no_address")


class EmailQueue(Base):
    """An email the app sends by itself (S, 2026-12-23: leave approvals, the weekly HR email). It is saved with the
    change it is about and sent a few seconds later by app/mail_worker.py. The words are removed once it is sent;
    the row stays as a record of who was emailed. 'no_address': nobody to send to had an email."""

    __tablename__ = "email_queue"
    __table_args__ = (
        CheckConstraint(_in("status", EMAIL_STATUSES), name="ck_email_queue_status"),
        Index("ix_email_queue_leave", "leave_id"),
        Index("ix_email_queue_waiting", "next_try_at", postgresql_where=text("status = 'waiting'")),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    to_address: Mapped[str] = mapped_column(String(200), nullable=False)
    subject: Mapped[str] = mapped_column(String(300), nullable=False)
    html: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    text: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    kind: Mapped[str] = mapped_column(
        String(20), nullable=False
    )  # leave_step | leave_approved | weekly | passport_release | leave_salary
    once_key: Mapped[str | None] = mapped_column(String(80), unique=True)  # the same key is never sent twice
    leave_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("leave_requests.id", ondelete="CASCADE"))
    step: Mapped[str] = mapped_column(String(20), nullable=False, server_default="")
    status: Mapped[str] = mapped_column(String(10), nullable=False, server_default="waiting")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    last_error: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    next_try_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
