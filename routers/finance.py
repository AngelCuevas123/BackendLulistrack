from calendar import monthrange
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from auth import verificar_administrador
from database import get_db
from models import OrderDB, OrderItemDB


router = APIRouter(prefix="/finance", tags=["Finance"])
MEXICO_TZ = ZoneInfo("America/Mexico_City")
MONTH_NAMES = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre")
MONTH_ABBR = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic")


def _period_bounds(period: str, today: date):
    if period == "week":
        start = today - timedelta(days=today.weekday())
        end = min(start + timedelta(days=7), today + timedelta(days=1))
        previous_start = start - timedelta(days=7)
        previous_end = previous_start + (end - start)
        labels = [start + timedelta(days=i) for i in range(7)]
    else:
        start = today.replace(day=1)
        next_month = (
            date(start.year + 1, 1, 1)
            if start.month == 12
            else date(start.year, start.month + 1, 1)
        )
        end = min(next_month, today + timedelta(days=1))
        previous_start = (
            date(start.year - 1, 12, 1)
            if start.month == 1
            else date(start.year, start.month - 1, 1)
        )
        previous_month_end = start
        elapsed_days = (end - start).days
        previous_end = min(
            previous_start + timedelta(days=elapsed_days),
            previous_month_end
        )
        labels = [
            date(start.year, start.month, day)
            for day in range(1, monthrange(start.year, start.month)[1] + 1)
        ]
    return start, end, previous_start, previous_end, labels


def _summarize_orders(orders):
    gross = sum(
        (Decimal(str(order.subtotal_amount or 0)) for order in orders),
        Decimal("0.00")
    )
    commission = sum(
        (Decimal(str(order.commission_amount or 0)) for order in orders),
        Decimal("0.00")
    )
    digital_orders = [order for order in orders if order.payment_method == "digital"]
    cash_orders = [order for order in orders if order.payment_method != "digital"]
    digital_sales = sum(
        (Decimal(str(order.subtotal_amount or 0)) for order in digital_orders),
        Decimal("0.00")
    )
    cash_sales = sum(
        (Decimal(str(order.subtotal_amount or 0)) for order in cash_orders),
        Decimal("0.00")
    )
    return {
        "sales": round(float(gross), 2),
        "commission_estimated": round(float(commission), 2),
        "merchant_net_estimated": round(float(gross - commission), 2),
        "orders": len(orders),
        "average_order": round(float(gross / len(orders)), 2) if orders else 0,
        "payment_methods": {
            "cash": {"sales": round(float(cash_sales), 2), "orders": len(cash_orders)},
            "digital": {"sales": round(float(digital_sales), 2), "orders": len(digital_orders)}
        }
    }


@router.get("/summary")
def get_finance_summary(
    period: str = Query("month", pattern="^(week|month)$"),
    db: Session = Depends(get_db),
    usuario: dict = Depends(verificar_administrador)
):
    """
    Indicadores financieros basados exclusivamente en pedidos entregados.
    La fecha de reconocimiento es proof_timestamp; los pedidos históricos
    sin evidencia/fecha de entrega se excluyen para no inventar ventas.
    """
    today = datetime.now(MEXICO_TZ).date()
    start, end, previous_start, previous_end, labels = _period_bounds(period, today)

    # proof_timestamp se guarda como UTC sin tzinfo en PostgreSQL.
    # Los periodos se definen en hora de México y sus límites se convierten a UTC.
    def mexico_midnight_as_utc_naive(day: date) -> datetime:
        return datetime.combine(
            day, datetime.min.time(), tzinfo=MEXICO_TZ
        ).astimezone(timezone.utc).replace(tzinfo=None)

    start_dt = mexico_midnight_as_utc_naive(start)
    end_dt = mexico_midnight_as_utc_naive(end)
    previous_start_dt = mexico_midnight_as_utc_naive(previous_start)
    previous_end_dt = mexico_midnight_as_utc_naive(previous_end)

    current_orders = db.query(OrderDB).filter(
        OrderDB.status == "entregado",
        OrderDB.proof_timestamp.isnot(None),
        OrderDB.subtotal_amount.isnot(None),
        OrderDB.proof_timestamp >= start_dt,
        OrderDB.proof_timestamp < end_dt,
        or_(OrderDB.payment_method != "digital", OrderDB.payment_status == "approved")
    ).all()

    previous_orders = db.query(OrderDB).filter(
        OrderDB.status == "entregado",
        OrderDB.proof_timestamp.isnot(None),
        OrderDB.subtotal_amount.isnot(None),
        OrderDB.proof_timestamp >= previous_start_dt,
        OrderDB.proof_timestamp < previous_end_dt,
        or_(OrderDB.payment_method != "digital", OrderDB.payment_status == "approved")
    ).all()

    current = _summarize_orders(current_orders)
    previous = _summarize_orders(previous_orders)

    current_ids = [order.id for order in current_orders]
    product_rows = []
    if current_ids:
        rows = db.query(
            OrderItemDB.product_name,
            func.sum(OrderItemDB.quantity).label("units_sold"),
            func.sum(OrderItemDB.quantity * OrderItemDB.unit_price).label("sales")
        ).filter(
            OrderItemDB.order_id.in_(current_ids)
        ).group_by(
            OrderItemDB.product_name
        ).order_by(
            func.sum(OrderItemDB.quantity * OrderItemDB.unit_price).desc()
        ).all()

        product_rows = [
            {
                "product_name": row.product_name,
                "units_sold": int(row.units_sold or 0),
                "sales": round(float(row.sales or 0), 2)
            }
            for row in rows
        ]

    daily_map = {day.isoformat(): {"sales": 0.0, "orders": 0} for day in labels}
    for order in current_orders:
        delivered_at_utc = order.proof_timestamp.replace(tzinfo=timezone.utc)
        local_delivery_day = delivered_at_utc.astimezone(MEXICO_TZ).date()
        day_key = local_delivery_day.isoformat()
        if day_key not in daily_map:
            continue
        daily_map[day_key]["sales"] += float(order.subtotal_amount or 0)
        daily_map[day_key]["orders"] += 1

    daily_sales = [
        {
            "date": day.isoformat(),
            "label": f"{day.day} {MONTH_ABBR[day.month - 1]}",
            "sales": round(daily_map[day.isoformat()]["sales"], 2),
            "orders": daily_map[day.isoformat()]["orders"]
        }
        for day in labels
    ]

    def change_percent(current_value, previous_value):
        if previous_value == 0:
            return None
        return round(((current_value - previous_value) / previous_value) * 100, 1)

    period_label = (
        f"Semana del {start.strftime('%d/%m/%Y')}"
        if period == "week"
        else f"{MONTH_NAMES[start.month - 1]} {start.year}"
    )

    return {
        "period": period,
        "period_label": period_label,
        "currency": "MXN",
        "recognition_basis": "delivered_orders",
        "current": current,
        "previous": previous,
        "changes": {
            "sales_percent": change_percent(current["sales"], previous["sales"]),
            "orders_percent": change_percent(current["orders"], previous["orders"]),
            "average_order_percent": change_percent(current["average_order"], previous["average_order"])
        },
        "daily_sales": daily_sales,
        "top_products": product_rows,
        "note": "Las ventas se reconocen al entregar el pedido. Se excluyen pedidos históricos sin importes registrados. La comisión es estimada con la tasa guardada en cada pedido; no representa todavía liquidaciones reales de Mercado Pago."
    }
