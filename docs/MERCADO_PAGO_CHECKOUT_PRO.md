# Mercado Pago Checkout Pro — Lulistrack 3.0

Esta primera integración usa Checkout Pro mediante Preferences API (flujo clásico, que Mercado Pago mantiene soportado). La documentación actual también ofrece Checkout Pro vía Orders API como flujo recomendado para nuevas integraciones; conviene migrar a ese flujo antes de una salida comercial amplia. El comprador paga en Mercado Pago; el backend valida la notificación firmada y consulta el pago directamente con Mercado Pago antes de marcarlo como aprobado.

## Modelo de cobro actual

- **Modelo A:** el pago digital se acredita en la cuenta de Mercado Pago asociada al `MP_ACCESS_TOKEN` configurado en Render.
- Lulistrack registra el subtotal, la comisión del 10% y el estado del pago.
- La liquidación al comercio se realiza por fuera de esta primera versión. No hay split automático ni conexión OAuth de cuentas de vendedores en esta entrega.
- El enlace público de seguimiento del cliente permanece sin cambios.
- Los pedidos en efectivo mantienen el cobro al recibir.
- Los pedidos digitales no se pueden asignar a un repartidor hasta que el webhook confirme un pago aprobado.

## Migración de base de datos

Antes de desplegar el backend, ejecutar una sola vez en Supabase SQL Editor:

`migrations/20261203_add_payment_fields.sql`

La migración agrega el método y estado de pago, los identificadores de Mercado Pago, el enlace de checkout y la fecha de pago.

## Variables de entorno en Render

Configurar en **Render → BackendLulistrack → Environment**:

| Variable | Valor |
|---|---|
| `MP_ACCESS_TOKEN` | Access Token de prueba de la aplicación Mercado Pago durante desarrollo; cambiar por el de producción al liberar |
| `MP_WEBHOOK_SECRET` | Clave secreta generada en Mercado Pago → Tus integraciones → Webhooks |
| `BACKEND_PUBLIC_URL` | `https://backendlulistrack.onrender.com` |
| `DASHBOARD_PUBLIC_URL` | `https://lulistrack-dashboard.vercel.app` |

No guardar Access Tokens ni secretos en el repositorio, en el frontend ni en mensajes.

## Configurar Webhooks en Mercado Pago

1. Crear una aplicación en Tus integraciones y obtener credenciales de prueba.
2. En Webhooks, configurar la URL:
   `https://backendlulistrack.onrender.com/payments/webhook`
3. Para esta integración de Checkout Pro mediante Preferences API, activar el evento **Pagos** (`payment`).
4. Copiar la clave secreta generada y guardarla en Render como `MP_WEBHOOK_SECRET`.
5. Usar credenciales y cuentas de prueba para verificar el flujo antes de activar producción.

## Flujo operativo

1. El administrador registra el pedido y selecciona efectivo o Mercado Pago.
2. Para Mercado Pago, el dashboard solicita al backend generar el checkout y muestra el enlace para compartirlo con el cliente.
3. El cliente paga en Mercado Pago.
4. Mercado Pago envía el webhook. El backend valida `x-signature`, consulta `/v1/payments/{id}` y comprueba referencia, moneda e importe.
5. Solo si Mercado Pago informa `approved` y el importe coincide, el pedido queda como pagado.
6. El administrador ya puede asignarlo al repartidor.

El redirect del navegador no confirma un pago. La fuente de verdad es la consulta servidor-a-servidor después de validar el webhook.

## Pendiente antes de producción

- Ejecutar migración.
- Configurar credenciales de prueba y Webhook.
- Probar aprobados, rechazados, pendientes, reintentos y notificaciones duplicadas.
- Validar reembolsos y contracargos; el panel financiero actual no liquida ni descuenta automáticamente esos importes.
- Revisar el modelo de liquidación, obligaciones fiscales y términos de Mercado Pago antes de cobrar a nombre de múltiples comercios.
