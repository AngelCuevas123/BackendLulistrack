
import os
import base64
import binascii
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Depends
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError
from sqlalchemy import func, or_, text
from typing import List
from uuid import uuid4
from decimal import Decimal, ROUND_HALF_UP

from storage import subir_evidencia, obtener_url_temporal
from database import get_db
from models import (
    OrderDB,
    DriverDB,
    DriverLocationDB,
    InventoryProductDB,
    OrderItemDB
)
from schemas import (
    OrderCreate,
    OrderResponse,
    OrderAssign,
    OrderPriorityUpdate,
    ProofSubmission,
    OrderTrackingResponse
)
from auth import obtener_usuario_actual, verificar_administrador
from services.notification_service import enviar_notificacion_repartidor


router = APIRouter(prefix="/orders", tags=["Orders"])

# Comisión inicial propuesta: 10% del subtotal de productos.
COMMISSION_RATE = Decimal("0.10")


def money(value: Decimal) -> float:
    return float(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


# Buscar pedido por ID o numero de seguimiento
def find_order(db: Session, order_id: str, *, for_update: bool = False):
    clean_id = order_id.replace("#", "").strip().lower()

    query = db.query(OrderDB).filter(
        or_(
            func.lower(OrderDB.id) == clean_id,
            func.lower(func.replace(OrderDB.id, "#", "")) == clean_id,
            func.lower(
                func.replace(OrderDB.tracking_number, "#", "")
            ) == clean_id
        )
    )

    # Bloquea la fila durante la finalización para serializar reintentos concurrentes.
    if for_update:
        query = query.with_for_update()

    return query.first()


# Obtener el perfil del repartidor autenticado
def obtener_repartidor(usuario: dict, db: Session):
    driver = db.query(DriverDB).filter(
        DriverDB.auth_user_id == usuario["id"]
    ).first()

    if not driver:
        raise HTTPException(
            status_code=403,
            detail="Esta cuenta no tiene un perfil de repartidor autorizado"
        )

    return driver


# Consulta publica de seguimiento: solo devuelve datos no sensibles
@router.get("/track/{tracking_number}", response_model=OrderTrackingResponse)
def track_order_public(
    tracking_number: str,
    db: Session = Depends(get_db)
):
    numero_limpio = tracking_number.replace("#", "").strip().lower()

    if not numero_limpio:
        raise HTTPException(
            status_code=404,
            detail="Pedido no encontrado"
        )

    order = db.query(OrderDB).filter(
        func.lower(
            func.replace(OrderDB.tracking_number, "#", "")
        ) == numero_limpio
    ).first()

    if not order:
        raise HTTPException(
            status_code=404,
            detail="Pedido no encontrado"
        )

    current_location = None

    # Solo compartir la ubicación reciente mientras el pedido está en tránsito.
    if order.status == "en_transito" and order.driver_id:
        current_location = db.query(DriverLocationDB).filter(
            DriverLocationDB.driver_id == order.driver_id,
            DriverLocationDB.updated_at >= func.now() - timedelta(minutes=5)
        ).first()

    return {
        "tracking_number": order.tracking_number,
        "status": order.status,
        "estimated_time": order.estimated_time,
        "proof_timestamp": order.proof_timestamp,
        "current_location": current_location
    }


# 1. Consultar pedidos activos (solo administrador)
@router.get("/active", response_model=List[OrderResponse])
def get_active_orders(
    db: Session = Depends(get_db),
    usuario: dict = Depends(verificar_administrador)
):
    return db.query(OrderDB).filter(
        OrderDB.status != "entregado"
    ).all()


# 2. Consultar todos los pedidos (solo administrador)
@router.get("/", response_model=List[OrderResponse])
def get_all_orders(
    db: Session = Depends(get_db),
    usuario: dict = Depends(verificar_administrador)
):
    return db.query(OrderDB).order_by(OrderDB.created_at.desc().nullslast()).all()


# 3. Consultar historial de entregas (solo administrador)
@router.get("/completed", response_model=List[OrderResponse])
def get_completed_orders(
    db: Session = Depends(get_db),
    usuario: dict = Depends(verificar_administrador)
):
    return db.query(OrderDB).filter(
        OrderDB.status == "entregado"
    ).order_by(OrderDB.proof_timestamp.desc().nullslast()).all()


# 4. Consultar pedidos activos del repartidor autenticado
@router.get("/my", response_model=List[OrderResponse])
def get_my_orders(
    usuario: dict = Depends(obtener_usuario_actual),
    db: Session = Depends(get_db)
):
    driver = obtener_repartidor(usuario, db)

    return db.query(OrderDB).filter(
        OrderDB.driver_id == driver.driver_id,
        OrderDB.status != "entregado"
    ).all()


# 5. Consultar historial de entregas del repartidor autenticado
@router.get("/my/completed", response_model=List[OrderResponse])
def get_my_completed_orders(
    usuario: dict = Depends(obtener_usuario_actual),
    db: Session = Depends(get_db)
):
    driver = obtener_repartidor(usuario, db)

    return db.query(OrderDB).filter(
        OrderDB.driver_id == driver.driver_id,
        OrderDB.status == "entregado"
    ).all()


# 6. Consultar pedidos disponibles para los repartidores
@router.get("/available", response_model=List[OrderResponse])
def get_available_orders(
    usuario: dict = Depends(obtener_usuario_actual),
    db: Session = Depends(get_db)
):
    obtener_repartidor(usuario, db)

    return db.query(OrderDB).filter(
        OrderDB.driver_id.is_(None),
        OrderDB.status == "pendiente",
        or_(
            OrderDB.payment_method.is_(None),
            OrderDB.payment_method != "digital",
            OrderDB.payment_status == "approved"
        )
    ).all()


# 7. Registrar un nuevo pedido (solo administrador)
@router.post("/", response_model=OrderResponse, status_code=201)
def create_order(
    order: OrderCreate,
    db: Session = Depends(get_db),
    usuario: dict = Depends(verificar_administrador)
):
    sequence_value = db.execute(
        text("SELECT nextval('order_tracking_number_seq')")
    ).scalar_one()
    tracking_number = (
        f"LUL-{datetime.now(ZoneInfo('America/Mexico_City')).strftime('%Y%m%d')}-"
        f"{sequence_value:06d}"
    )

    new_order = OrderDB(
        id=f"ord-{uuid4().hex[:10]}",
        tracking_number=tracking_number,
        client_name=order.client_name,
        address=order.address,
        colony=order.colony or order.locality or "",
        postal_code=order.postal_code,
        state=order.state,
        municipality=order.municipality,
        locality=order.locality,
        street=order.street,
        exterior_number=order.exterior_number,
        interior_number=order.interior_number,
        address_references=order.address_references,
        estimated_time=order.estimated_time,
        is_priority=order.is_priority,
        payment_method=order.payment_method,
        payment_status=("pending" if order.payment_method == "digital" else "cash_on_delivery"),
        latitude=order.latitude,
        longitude=order.longitude,
        status="pendiente"
    )

    db.add(new_order)

    try:
        # Validar y descontar existencias dentro de la misma transacción
        # para impedir que dos pedidos consuman simultáneamente el mismo stock.
        cantidades = {}
        for item in order.items:
            cantidades[item.product_id] = (
                cantidades.get(item.product_id, 0) + item.quantity
            )

        subtotal = Decimal("0.00")
        for product_id, quantity in sorted(cantidades.items()):
            product = db.query(InventoryProductDB).filter(
                InventoryProductDB.id == product_id
            ).with_for_update().first()

            if not product or not product.is_active:
                raise HTTPException(
                    status_code=409,
                    detail="Uno de los productos seleccionados ya no está disponible"
                )

            if product.stock_quantity < quantity:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"Stock insuficiente para {product.name}. "
                        f"Disponible: {product.stock_quantity}; solicitado: {quantity}."
                    )
                )

            product.stock_quantity -= quantity
            subtotal += Decimal(str(product.unit_price)) * quantity

            db.add(OrderItemDB(
                id=f"itm-{uuid4().hex[:10]}",
                order_id=new_order.id,
                product_id=product.id,
                product_name=product.name,
                sku=product.sku,
                quantity=quantity,
                unit_price=product.unit_price
            ))

        commission = (subtotal * COMMISSION_RATE).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        new_order.subtotal_amount = money(subtotal)
        new_order.commission_rate = float(COMMISSION_RATE)
        new_order.commission_amount = money(commission)
        # El repartidor cobra al cliente solo el subtotal; la comisión se descuenta al comercio.
        new_order.amount_to_collect = money(subtotal)

        db.commit()
        db.refresh(new_order)

    except HTTPException:
        db.rollback()
        raise

    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Ya existe un pedido con ese número de seguimiento"
        )

    except Exception:
        db.rollback()
        raise

    return new_order


# Actualizar prioridad de un pedido (solo administrador)
@router.patch("/{order_id}/priority", response_model=OrderResponse)
def update_order_priority(
    order_id: str,
    update: OrderPriorityUpdate,
    db: Session = Depends(get_db),
    usuario: dict = Depends(verificar_administrador)
):
    order = find_order(db, order_id)

    if not order:
        raise HTTPException(status_code=404, detail="Pedido no encontrado")

    if order.status == "entregado" and update.is_priority:
        raise HTTPException(
            status_code=409,
            detail="No se puede marcar como prioritario un pedido ya entregado"
        )

    order.is_priority = update.is_priority
    db.commit()
    db.refresh(order)
    return order


# 8. Asignar un pedido a un repartidor (solo administrador)
@router.patch("/{order_id}/assign", response_model=OrderResponse)
def assign_order(
    order_id: str,
    assignment: OrderAssign,
    db: Session = Depends(get_db),
    usuario: dict = Depends(verificar_administrador)
):
    order = find_order(db, order_id)

    if not order:
        raise HTTPException(
            status_code=404,
            detail="Pedido no encontrado"
        )

    if order.status == "entregado":
        raise HTTPException(
            status_code=400,
            detail="El pedido ya fue entregado"
        )

    if order.payment_method == "digital" and order.payment_status != "approved":
        raise HTTPException(
            status_code=409,
            detail="El pedido no puede asignarse hasta que Mercado Pago confirme el pago"
        )

    driver = db.query(DriverDB).filter(
        DriverDB.driver_id == assignment.driver_id
    ).first()

    if not driver:
        raise HTTPException(
            status_code=404,
            detail="Repartidor no encontrado"
        )

    order.driver_id = driver.driver_id
    order.status = "en_transito"

    db.commit()
    db.refresh(order)

    # Enviar notificación push al repartidor asignado
    # Un error de Firebase no debe cancelar la asignación del pedido
    try:
        resultado = enviar_notificacion_repartidor(
            db=db,
            driver_id=driver.driver_id,
            titulo="¡Nuevo pedido asignado!",
            cuerpo=(
                f"Se te asignó el pedido {order.tracking_number}. "
                "Revisa los detalles en Lulistrack."
            ),
            datos={
                "type": "order_assigned",
                "order_id": order.id,
                "tracking_number": order.tracking_number
            }
        )

        print(f"Resultado de notificación FCM: {resultado}")

    except Exception as e:
        print(f"Error al enviar notificación FCM: {repr(e)}")

    return order


# 9. Tomar un pedido disponible como repartidor
@router.post("/{order_id}/claim", response_model=OrderResponse)
def claim_order(
    order_id: str,
    usuario: dict = Depends(obtener_usuario_actual),
    db: Session = Depends(get_db)
):
    driver = obtener_repartidor(usuario, db)

    order = find_order(db, order_id)

    if not order:
        raise HTTPException(
            status_code=404,
            detail="Pedido no encontrado"
        )

    if order.payment_method == "digital" and order.payment_status != "approved":
        raise HTTPException(
            status_code=409,
            detail="El pedido todavía no tiene un pago digital aprobado"
        )

    # Actualizacion atomica para evitar que dos repartidores
    # puedan tomar el mismo pedido.
    updated = db.query(OrderDB).filter(
        OrderDB.id == order.id,
        OrderDB.driver_id.is_(None),
        OrderDB.status == "pendiente"
    ).update(
        {
            OrderDB.driver_id: driver.driver_id,
            OrderDB.status: "en_transito"
        },
        synchronize_session=False
    )

    if updated == 0:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Este pedido ya fue tomado por otro repartidor"
        )

    db.commit()
    db.refresh(order)

    return order


# 10. Completar pedido y registrar evidencia
# Solamente el repartidor asignado puede completar el pedido
@router.post("/{order_id}/complete")
def complete_order(
    order_id: str,
    proof: ProofSubmission,
    usuario: dict = Depends(obtener_usuario_actual),
    db: Session = Depends(get_db)
):
    driver = obtener_repartidor(usuario, db)

    # El bloqueo evita que dos solicitudes simultáneas incrementen dos veces
    # el contador del repartidor o reemplacen evidencia de una entrega confirmada.
    order = find_order(db, order_id, for_update=True)

    if not order:
        raise HTTPException(
            status_code=404,
            detail="Pedido no encontrado"
        )

    if order.driver_id != driver.driver_id:
        raise HTTPException(
            status_code=403,
            detail="Este pedido no esta asignado a tu cuenta"
        )

    if order.status == "entregado":
        # Respuesta idempotente: permite reintentar una entrega cuyo primer
        # envío pudo completarse en el servidor aunque el móvil perdiera la respuesta.
        return {
            "success": True,
            "already_completed": True,
            "message": "Este pedido ya estaba registrado como entregado",
            "order_id": order.id,
            "photo_path": order.photo_path,
            "signature": order.signature,
            "proof_timestamp": order.proof_timestamp
        }

    # Convertir imagenes Base64 a bytes
    def decodificar_imagen(valor: str):
        if valor.startswith("data:") and "," in valor:
            valor = valor.split(",", 1)[1]

        try:
            contenido = base64.b64decode(valor, validate=True)

        except (binascii.Error, ValueError):
            raise HTTPException(
                status_code=400,
                detail="Formato de imagen invalido"
            )

        if not contenido:
            raise HTTPException(
                status_code=400,
                detail="La imagen esta vacia"
            )

        if len(contenido) > 5 * 1024 * 1024:
            raise HTTPException(
                status_code=413,
                detail="La imagen supera los 5 MB"
            )

        return contenido

    foto = decodificar_imagen(proof.photo_base64)
    firma = decodificar_imagen(proof.signature_base64)

    try:
        # Subir fotografia a Supabase Storage
        ruta_foto = subir_evidencia(
            contenido=foto,
            extension="jpg",
            tipo_contenido="image/jpeg",
            order_id=order.id,
            carpeta="fotografias"
        )

        # Subir firma a Supabase Storage
        ruta_firma = subir_evidencia(
            contenido=firma,
            extension="png",
            tipo_contenido="image/png",
            order_id=order.id,
            carpeta="firmas"
        )

        # Guardar las rutas en PostgreSQL
        order.photo_path = ruta_foto
        order.signature = ruta_firma
        # Guardar siempre UTC-naive porque la columna PostgreSQL es TIMESTAMP WITHOUT TIME ZONE.
        # Los clientes actualizados envían ISO-8601 con offset; los antiguos sin offset
        # se interpretan como UTC para mantener la convención usada por los registros existentes.
        delivered_at = proof.timestamp
        if delivered_at.tzinfo is None:
            delivered_at = delivered_at.replace(tzinfo=timezone.utc)
        order.proof_timestamp = delivered_at.astimezone(timezone.utc).replace(tzinfo=None)
        order.status = "entregado"

        # Actualizar entregas del repartidor
        driver.completed_deliveries = (
            driver.completed_deliveries or 0
        ) + 1

        db.commit()
        db.refresh(order)

        return {
            "success": True,
            "message": "Pedido completado correctamente",
            "order_id": order.id,
            "photo_path": order.photo_path,
            "signature": order.signature,
            "proof_timestamp": order.proof_timestamp
        }

    except HTTPException:
        db.rollback()
        raise

    except Exception as e:
        db.rollback()
        print(f"Error al guardar evidencia: {repr(e)}")

        raise HTTPException(
            status_code=500,
            detail="No se pudo guardar la evidencia de entrega"
        )


# 11. Consultar evidencias de una entrega
# Administrador o repartidor asignado
@router.get("/{order_id}/evidence")
def get_order_evidence(
    order_id: str,
    usuario: dict = Depends(obtener_usuario_actual),
    db: Session = Depends(get_db)
):
    order = find_order(db, order_id)

    if not order:
        raise HTTPException(
            status_code=404,
            detail="Pedido no encontrado"
        )

    # Obtener todos los IDs de administradores configurados
    admin_ids = set()

    ids_configurados = os.getenv("ADMIN_USER_IDS", "")

    admin_ids.update(
        identificador.strip()
        for identificador in ids_configurados.split(",")
        if identificador.strip()
    )

    admin_id_actual = os.getenv("ADMIN_USER_ID", "").strip()

    if admin_id_actual:
        admin_ids.add(admin_id_actual)

    # Comprobar si el usuario autenticado es administrador
    es_admin = usuario.get("id") in admin_ids

    # Si no es administrador, comprobar que sea el repartidor asignado
    if not es_admin:
        driver = obtener_repartidor(usuario, db)

        if order.driver_id != driver.driver_id:
            raise HTTPException(
                status_code=403,
                detail="No tienes permiso para consultar estas evidencias"
            )

    if order.status != "entregado":
        raise HTTPException(
            status_code=400,
            detail="El pedido todavia no ha sido entregado"
        )

    if not order.photo_path or not order.signature:
        raise HTTPException(
            status_code=404,
            detail="No se encontraron evidencias de entrega"
        )

    try:
        # Generar enlaces temporales de Supabase
        foto_url = obtener_url_temporal(order.photo_path)
        firma_url = obtener_url_temporal(order.signature)

        return {
            "order_id": order.id,
            "tracking_number": order.tracking_number,
            "client_name": order.client_name,
            "photo_url": foto_url,
            "signature_url": firma_url,
            "proof_timestamp": order.proof_timestamp
        }

    except Exception as e:
        print(f"Error al consultar evidencias: {repr(e)}")

        raise HTTPException(
            status_code=500,
            detail="No se pudieron consultar las evidencias"
        )
