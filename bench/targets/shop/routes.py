"""Route table: path pattern -> handler module (used by galen endpoint scoping)."""
ROUTES = {
    "GET /api/orders/{id}": "gateway.service",
    "GET /orders/{id}": "orders.service",
    "GET /stock/{sku}": "inventory.service",
}
