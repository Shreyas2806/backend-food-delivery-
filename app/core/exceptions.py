class AppError(Exception):
    def __init__(self, code: str, message: str, status_code: int):
        self.code = code
        self.message = message
        self.status_code = status_code
        super().__init__(message)


class InvalidCredentialsError(AppError):
    def __init__(self):
        super().__init__("INVALID_CREDENTIALS", "Invalid email or password", 401)


class InvalidJWTError(AppError):
    def __init__(self):
        super().__init__("INVALID_TOKEN", "Invalid or malformed JWT", 401)


class ExpiredTokenError(AppError):
    def __init__(self):
        super().__init__("TOKEN_EXPIRED", "JWT has expired", 401)


class InsufficientPermissionsError(AppError):
    def __init__(self):
        super().__init__("FORBIDDEN", "Insufficient permissions", 403)


class DuplicateEmailError(AppError):
    def __init__(self):
        super().__init__("EMAIL_EXISTS", "A user with this email already exists", 409)


class UserNotFoundError(AppError):
    def __init__(self):
        super().__init__("USER_NOT_FOUND", "User not found", 404)


class RiderNotFoundError(AppError):
    def __init__(self):
        super().__init__("RIDER_NOT_FOUND", "Rider profile not found", 404)


class RestaurantNotFoundError(AppError):
    def __init__(self):
        super().__init__("RESTAURANT_NOT_FOUND", "Restaurant not found", 404)


class RestaurantUnavailableError(AppError):
    def __init__(self):
        super().__init__("RESTAURANT_UNAVAILABLE", "Restaurant is currently unavailable", 409)


class MenuItemNotFoundError(AppError):
    def __init__(self):
        super().__init__("MENU_ITEM_NOT_FOUND", "Menu item not found", 404)


class MenuItemUnavailableError(AppError):
    def __init__(self, item_name: str | None = None):
        message = f"Menu item '{item_name}' is currently unavailable" if item_name else "Menu item is currently unavailable"
        super().__init__("MENU_ITEM_UNAVAILABLE", message, 409)


class InvalidOrderItemsError(AppError):
    def __init__(self, message: str = "Invalid order items"):
        super().__init__("INVALID_ORDER_ITEMS", message, 400)


class InvalidQuantityError(AppError):
    def __init__(self, message: str = "Item quantity must be a positive integer"):
        super().__init__("INVALID_QUANTITY", message, 400)


class InvalidDeliveryLocationError(AppError):
    def __init__(self, message: str = "Invalid delivery location coordinates"):
        super().__init__("INVALID_DELIVERY_LOCATION", message, 400)


class OrderNotFoundError(AppError):
    def __init__(self):
        super().__init__("ORDER_NOT_FOUND", "Order does not exist", 404)


class OrderAccessDeniedError(AppError):
    def __init__(self, message: str = "You do not have permission to access this order"):
        super().__init__("ORDER_ACCESS_DENIED", message, 403)


class RiderNotAssignedError(AppError):
    def __init__(self, message: str = "Only the assigned rider can perform this action"):
        super().__init__("RIDER_NOT_ASSIGNED", message, 403)


class IdempotencyKeyRequiredError(AppError):
    def __init__(self):
        super().__init__("IDEMPOTENCY_KEY_REQUIRED", "Idempotency-Key header is required and must be non-empty", 400)


class IdempotencyKeyReusedError(AppError):
    def __init__(self):
        super().__init__("IDEMPOTENCY_KEY_REUSED", "Idempotency key already used with different request data", 409)


class InvalidStatusTransitionError(AppError):
    def __init__(self, current_status: str, target_status: str):
        super().__init__(
            "INVALID_STATUS_TRANSITION",
            f"Cannot transition from {current_status} to {target_status}",
            409,
        )


class PaymentRequiredError(AppError):
    def __init__(self):
        super().__init__("PAYMENT_REQUIRED", "Payment must succeed before order acceptance", 409)


class CancellationNotAllowedError(AppError):
    def __init__(self, message: str = "Order cannot be cancelled in its current state", status_code: int = 409):
        super().__init__("CANCELLATION_NOT_ALLOWED", message, status_code)


class MissingSignatureError(AppError):
    def __init__(self):
        super().__init__("MISSING_SIGNATURE", "Missing X-Signature header", 401)


class InvalidSignatureFormatError(AppError):
    def __init__(self, message: str = "Malformed X-Signature header"):
        super().__init__("INVALID_SIGNATURE_FORMAT", message, 401)


class InvalidSignatureError(AppError):
    def __init__(self):
        super().__init__("INVALID_SIGNATURE", "Webhook signature verification failed", 401)


class InvalidTimestampError(AppError):
    def __init__(self):
        super().__init__("INVALID_TIMESTAMP", "Invalid webhook timestamp", 401)


class WebhookExpiredError(AppError):
    def __init__(self):
        super().__init__("WEBHOOK_EXPIRED", "Webhook timestamp is outside the allowed tolerance window", 401)


class InvalidWebhookPayloadError(AppError):
    def __init__(self, message: str = "Invalid webhook payload"):
        super().__init__("INVALID_WEBHOOK_PAYLOAD", message, 400)


class UnsupportedEventTypeError(AppError):
    def __init__(self, event_type: str):
        super().__init__("UNSUPPORTED_EVENT_TYPE", f"Unsupported payment event type: {event_type}", 400)


class PaymentEventReplayedError(AppError):
    def __init__(self):
        super().__init__("PAYMENT_EVENT_REPLAYED", "Payment webhook event has already been processed", 409)


class PaymentEventConflictError(AppError):
    def __init__(self, message: str = "Payment event ID conflicts with an existing payment event"):
        super().__init__("PAYMENT_EVENT_CONFLICT", message, 409)


class PaymentAlreadyProcessedError(AppError):
    def __init__(self):
        super().__init__("PAYMENT_ALREADY_PROCESSED", "Order has already been paid", 409)


class PaymentAmountMismatchError(AppError):
    def __init__(self):
        super().__init__("PAYMENT_AMOUNT_MISMATCH", "Payment amount does not match order total", 400)


class InvalidPaymentAmountError(AppError):
    def __init__(self, message: str = "Invalid payment amount"):
        super().__init__("INVALID_PAYMENT_AMOUNT", message, 422)


class OrderCancelledError(AppError):
    def __init__(self):
        super().__init__("ORDER_CANCELLED", "Order has been cancelled and cannot accept payment", 409)


class InvalidOrderStateError(AppError):
    def __init__(self, message: str = "Order is not in a valid state for payment"):
        super().__init__("INVALID_ORDER_STATE", message, 409)


class PaymentAccessDeniedError(AppError):
    def __init__(self):
        super().__init__("PAYMENT_ACCESS_DENIED", "You do not have permission to access payment details for this order", 403)


class PaymentProcessingFailedError(AppError):
    def __init__(self, message: str = "Payment processing failed"):
        super().__init__("PAYMENT_PROCESSING_FAILED", message, 500)


class RiderAccessDeniedError(AppError):
    def __init__(self, message: str = "You do not have permission to access or update this rider"):
        super().__init__("RIDER_ACCESS_DENIED", message, 403)


class RiderOfflineError(AppError):
    def __init__(self):
        super().__init__("RIDER_OFFLINE", "Rider is currently offline", 409)


class RiderLocationNotFoundError(AppError):
    def __init__(self):
        super().__init__("RIDER_LOCATION_NOT_FOUND", "Live rider location is not available", 404)


class RiderUnavailableError(AppError):
    def __init__(self):
        super().__init__("RIDER_UNAVAILABLE", "Rider is currently unavailable", 409)


class InvalidCoordinatesError(AppError):
    def __init__(self, message: str = "Invalid geographical coordinates"):
        super().__init__("INVALID_COORDINATES", message, 422)


class InvalidSearchRadiusError(AppError):
    def __init__(self, message: str = "Invalid search radius"):
        super().__init__("INVALID_SEARCH_RADIUS", message, 400)


class InvalidSearchLimitError(AppError):
    def __init__(self, message: str = "Invalid search limit"):
        super().__init__("INVALID_SEARCH_LIMIT", message, 400)


class RedisUnavailableError(AppError):
    def __init__(self):
        super().__init__("REDIS_UNAVAILABLE", "Location service is temporarily unavailable", 503)


class LocationUpdateFailedError(AppError):
    def __init__(self):
        super().__init__("LOCATION_UPDATE_FAILED", "Failed to update rider location", 503)


class LocationSearchFailedError(AppError):
    def __init__(self):
        super().__init__("LOCATION_SEARCH_FAILED", "Failed to search nearby riders", 503)


class OfferNotFoundError(AppError):
    def __init__(self):
        super().__init__("OFFER_NOT_FOUND", "Delivery offer not found", 404)


class OfferExpiredError(AppError):
    def __init__(self):
        super().__init__("OFFER_EXPIRED", "This delivery offer has expired", 409)


class OfferAlreadyAcceptedError(AppError):
    def __init__(self):
        super().__init__("OFFER_ALREADY_ACCEPTED", "This delivery offer has already been accepted", 409)


class OfferAlreadyRejectedError(AppError):
    def __init__(self):
        super().__init__("OFFER_ALREADY_REJECTED", "This delivery offer has already been rejected", 409)


class OfferAccessDeniedError(AppError):
    def __init__(self):
        super().__init__("OFFER_ACCESS_DENIED", "You do not have permission to access this delivery offer", 403)


class OfferNotPendingError(AppError):
    def __init__(self, message: str = "Delivery offer is no longer pending"):
        super().__init__("OFFER_NOT_PENDING", message, 409)


class OrderAlreadyAssignedError(AppError):
    def __init__(self):
        super().__init__("ORDER_ALREADY_ASSIGNED", "Order has already been assigned to a rider", 409)


class OrderNotReadyError(AppError):
    def __init__(self):
        super().__init__("ORDER_NOT_READY", "Order is not in READY status", 409)


class RiderCapacityExceededError(AppError):
    def __init__(self):
        super().__init__("RIDER_CAPACITY_EXCEEDED", "Rider has reached maximum active delivery capacity", 409)


class NoAvailableRiderError(AppError):
    def __init__(self):
        super().__init__("NO_AVAILABLE_RIDER", "No eligible rider is currently available", 409)


class DispatchFailedError(AppError):
    def __init__(self, message: str = "Dispatch processing failed"):
        super().__init__("DISPATCH_FAILED", message, 500)


class BrokerUnavailableError(AppError):
    def __init__(self):
        super().__init__("BROKER_UNAVAILABLE", "Message broker is temporarily unavailable", 503)
