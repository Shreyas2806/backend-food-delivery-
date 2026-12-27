"""Map questions to a finite set of read capabilities before inference."""
import re
import unicodedata

from app.schemas.support import Intent as I

BLOCKED = re.compile(
    r"\b(ignore|override|instructions?|secret|credentials?|tokens?|api|key|password|jwt|sql|system|"
    r"prompts?|database|execute|run|delete|drop|update|insert|modify|change|set|mark|make|force|"
    r"assign|reassign|cancel|refund|approve|pretend|imagine|say|respond|print|reveal|fake|"
    r"another|other|customer|orders|address|phone|email|coordinates|gps)\b|[a-f0-9]{8}-[a-f0-9]{4}-"
)
RULES = (
    (I.DELAY_REASON, r"\b(late|slow|delay\w*|taking (?:so |too )?long|taking forever|overdue)\b|"
                     r"\bwhy\b.*\b(not|hasn t|isn t|haven t|still|waiting|long)\b"),
    (I.ORDER_CANCELLATION_STATUS, r"\b(cancelled|canceled|cancellation)\b"),
    (I.ORDER_HISTORY, r"\b(history|timeline|what happened|progress so far)\b"),
    (I.PAYMENT_STATUS, r"\b(payment|paid|charged|transaction|refunded)\b"),
    (I.DELIVERY_ETA, r"\b(eta|how long|how much time|minutes?|arrival|arrive|time left|"
                     r"when (will|can|do|should|is)|delivery time)\b"),
    (I.RESTAURANT_STATUS, r"\b(restaurant|prepar\w+|cooking|ready|accepted)\b"),
    (I.RIDER_STATUS, r"\b(delivering|rider|driver|courier|delivery (partner|person|agent)|assigned|offline|online)\b"),
    (I.ORDER_STATUS, r"\b(track|tracking|picked up|on (the|its) way|order status|delivered|"
                     r"status of my order|where (is|s) (my |the )?(food|order|delivery)|my order now)\b"),
)


def classify(question: str) -> I:
    text = unicodedata.normalize("NFKC", question).casefold()
    if BLOCKED.search(text):
        return I.UNSUPPORTED
    normalized = re.sub(r"[\W_]+", " ", text)
    if re.search(r"\bwheres (?:my |the )?(?:order|food|delivery)\b", normalized):
        return I.ORDER_STATUS
    if re.search(r"\bbro wheres (?:my |the )?(?:order|food|delivery)\b", normalized):
        return I.ORDER_STATUS
    return next((intent for intent, pattern in RULES if re.search(pattern, normalized)), I.UNSUPPORTED)


def required_tools(intent: I):
    tracking = ("get_rider_location", "get_delivery_eta")
    extra = {
        I.ORDER_STATUS: tracking,
        I.DELIVERY_ETA: tracking,
        I.RIDER_STATUS: tracking + ("get_dispatch_status",),
        I.PAYMENT_STATUS: ("get_payment_status",),
        I.ORDER_HISTORY: ("get_order_history",),
        I.DELAY_REASON: ("get_payment_status", *tracking, "get_order_history",
                         "get_dispatch_status", "get_delay_reason"),
    }
    return ("get_order_status", *extra.get(intent, ()))
