import hashlib
import hmac
import os
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from auth import verificar_administrador
from database import get_db
from models import OrderDB


router = APIRouter(prefix="/payments", tags=["Payments"])
MP_API = "https://api.mercadopago.com"


def _money(value) -> Decimal:
    return Decimal(str(value or 0)).quantize(Decimal("0.01"))


def _verify_signature(signature: str, request_id: str, data_id: str, secret: str) -> bool:
    if not signature or not request_id or not data_id or not secret:
        return False
    parts = {}
    for part in signature.split(","):
        if "=" in part:
            key, value = part.strip().split("=", 1)
            parts[key] = value
    timestamp = parts.get("ts")
    received = parts.get("v1")
    if not timestamp or not received:
        return False
    manifest = f"id:{data_id};request-id:{request_id};ts:{timestamp};"
    expected = hmac.new(
        secret.encode("utf-8"),
        manifest.encode("utf-8"),
        hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected, received)


@router.post("/orders/{order_id}/checkout")
async def create_checkout(
    order_id: str,
    db: Session = Depends(get_db),
    usuario: dict = Depends(verificar_administrador)
):
    order = db.query(OrderDB).filter(OrderDB.id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Pedido no encontrado")
    if order.payment_method != "digital":
        raise HTTPException(status_code=409, detail="El pedido no está configurado para pago digital")

    token = os.getenv("MP_ACCESS_TOKEN", "").strip()
    if not token:
        raise HTTPException(
            status_code=503,
            detail="Mercado Pago todavía no está configurado en el servidor"
        )

    if order.status == "entregado":
        raise HTTPException(status_code=409, detail="No se puede cobrar un pedido ya entregado")
    if order.payment_status == "approved":
        raise HTTPException(status_code=409, detail="Este pedido ya tiene un pago aprobado")
    if order.payment_status == "pending" and order.mp_preference_id and order.payment_checkout_url:
        return {
            "order_id": order.id,
            "tracking_number": order.tracking_number,
            "payment_method": order.payment_method,
            "payment_status": order.payment_status,
            "amount": float(_money(order.subtotal_amount)),
            "currency": "MXN",
            "preference_id": order.mp_preference_id,
            "checkout_url": order.payment_checkout_url
        }
    if not order.subtotal_amount or _money(order.subtotal_amount) <= 0:
        raise HTTPException(status_code=409, detail="El pedido no tiene un importe válido para cobrar")

    backend_url = os.getenv(
        "BACKEND_PUBLIC_URL",
        "https://backendlulistrack.onrender.com"
    ).rstrip("/")
    dashboard_url = os.getenv(
        "DASHBOARD_PUBLIC_URL",
        "https://lulistrack-dashboard.vercel.app"
    ).rstrip("/")

    items = [
        {
            "id": item.sku,
            "title": item.product_name,
            "quantity": item.quantity,
            "currency_id": "MXN",
            "unit_price": float(_money(item.unit_price))
        }
        for item in order.items
    ]
    if not items:
        raise HTTPException(status_code=409, detail="El pedido no contiene productos")

    payload = {
        "items": items,
        "external_reference": order.id,
        "notification_url": f"{backend_url}/payments/webhook",
        "back_urls": {
            "success": f"{dashboard_url}/orders?payment=success",
            "pending": f"{dashboard_url}/orders?payment=pending",
            "failure": f"{dashboard_url}/orders?payment=failure"
        },
        "auto_return": "approved",
        "statement_descriptor": "LULISTRACK"
    }

    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            response = await client.post(
                f"{MP_API}/checkout/preferences",
                headers={"Authorization": f"Bearer {token}"},
                json=payload
            )
    except httpx.RequestError:
        raise HTTPException(status_code=503, detail="No se pudo conectar con Mercado Pago")

    if response.status_code not in (200, 201):
        print("MERCADO PAGO PREFERENCE ERROR:", response.status_code, response.text[:500])
        raise HTTPException(
            status_code=502,
            detail="Mercado Pago no pudo generar el enlace de pago"
        )

    preference = response.json()
    checkout_url = preference.get("init_point")
    preference_id = preference.get("id")
    if not checkout_url or not preference_id:
        raise HTTPException(status_code=502, detail="Mercado Pago devolvió una preferencia incompleta")

    order.payment_method = "digital"
    order.payment_status = "pending"
    order.mp_preference_id = str(preference_id)
    order.payment_checkout_url = checkout_url
    db.commit()
    db.refresh(order)

    return {
        "order_id": order.id,
        "tracking_number": order.tracking_number,
        "payment_method": order.payment_method,
        "payment_status": order.payment_status,
        "amount": float(_money(order.subtotal_amount)),
        "currency": "MXN",
        "preference_id": str(preference_id),
        "checkout_url": checkout_url
    }


@router.get("/orders/{order_id}")
def get_order_payment(
    order_id: str,
    db: Session = Depends(get_db),
    usuario: dict = Depends(verificar_administrador)
):
    order = db.query(OrderDB).filter(OrderDB.id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Pedido no encontrado")
    return {
        "order_id": order.id,
        "tracking_number": order.tracking_number,
        "payment_method": order.payment_method,
        "payment_status": order.payment_status,
        "amount": float(_money(order.subtotal_amount)),
        "checkout_url": order.payment_checkout_url,
        "mp_payment_id": order.mp_payment_id,
        "paid_at": order.paid_at
    }


@router.post("/webhook")
async def mercado_pago_webhook(
    request: Request,
    data_id: str | None = Query(default=None, alias="data.id"),
    db: Session = Depends(get_db)
):
    secret = os.getenv("MP_WEBHOOK_SECRET", "").strip()
    if not secret:
        raise HTTPException(status_code=503, detail="Webhook de Mercado Pago no configurado")

    body = await request.json()
    payment_id = data_id or str((body.get("data") or {}).get("id") or "")
    topic = request.query_params.get("type") or body.get("type")
    if topic != "payment" or not payment_id:
        return {"received": True, "ignored": True}

    if not _verify_signature(
        request.headers.get("x-signature", ""),
        request.headers.get("x-request-id", ""),
        payment_id,
        secret
    ):
        raise HTTPException(status_code=401, detail="Firma de notificación inválida")

    token = os.getenv("MP_ACCESS_TOKEN", "").strip()
    if not token:
        raise HTTPException(status_code=503, detail="Mercado Pago no está configurado")

    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            response = await client.get(
                f"{MP_API}/v1/payments/{payment_id}",
                headers={"Authorization": f"Bearer {token}"}
            )
    except httpx.RequestError:
        raise HTTPException(status_code=503, detail="No se pudo verificar el pago con Mercado Pago")

    if response.status_code != 200:
        raise HTTPException(status_code=502, detail="No se pudo consultar el pago en Mercado Pago")

    payment = response.json()
    external_reference = str(payment.get("external_reference") or "")
    order = db.query(OrderDB).filter(OrderDB.id == external_reference).with_for_update().first()
    if not order:
        return {"received": True, "ignored": True}

    if order.payment_method != "digital":
        raise HTTPException(status_code=409, detail="El pedido no está configurado para pago digital")

    try:
        paid_amount = _money(payment.get("transaction_amount"))
        expected_amount = _money(order.subtotal_amount)
    except (InvalidOperation, TypeError):
        raise HTTPException(status_code=400, detail="Importe de pago inválido")

    if payment.get("currency_id") != "MXN" or paid_amount != expected_amount:
        raise HTTPException(status_code=409, detail="El importe o la moneda del pago no coincide con el pedido")

    status = payment.get("status")
    status_map = {
        "approved": "approved",
        "rejected": "rejected",
        "cancelled": "cancelled",
        "refunded": "refunded"
    }
    order.payment_status = status_map.get(status, "pending")
    order.mp_payment_id = str(payment_id)
    if status == "approved" and not order.paid_at:
        order.paid_at = datetime.now(timezone.utc)

    db.commit()
    return {"received": True, "payment_status": order.payment_status}
