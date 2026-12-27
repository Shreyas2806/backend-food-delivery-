from urllib.parse import quote

from pydantic import AliasChoices, SecretStr, Field, PositiveFloat, PositiveInt, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True, allow_inf_nan=False)

    postgres_user: str = "tomato"
    postgres_password: str = "replace_before_first_run"
    postgres_db: str = "tomato"
    db_host: str = "db"
    db_port: int = 5432
    service_role: str = 'api'
    jwt_secret_key: str = ''
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 60
    enable_eval_endpoints: bool = False
    environment: str = "development"
    payment_webhook_secret: str = ''
    payment_webhook_tolerance_seconds: int = 300
    payment_provider: str = "mock"
    redis_host: str = "redis"
    redis_port: int = 6379
    redis_db: int = 0
    redis_password: str | None = None
    redis_max_connections: int = 100
    redis_socket_timeout_seconds: int = 3
    redis_connect_timeout_seconds: int = 3
    rider_location_ttl_seconds: int = 60
    rider_location_update_interval_seconds: int = 5
    rider_search_radius_km: float = 5.0
    rider_max_search_radius_km: float = 20.0
    rider_search_limit: int = 20
    rider_cleanup_interval_seconds: int = 30
    rabbitmq_host: str = "rabbitmq"
    rabbitmq_port: int = 5672
    rabbitmq_user: str = "tomato"
    rabbitmq_password: str = ""
    rabbitmq_vhost: str = "tomato"
    celery_broker_url: str | None = None
    celery_worker_concurrency: int = 4
    celery_worker_prefetch_multiplier: int = 1
    dispatch_search_radius_km: float = 5.0
    dispatch_max_radius_km: float = 20.0
    dispatch_radius_increment_km: float = 2.0
    dispatch_offer_timeout_seconds: int = 30
    dispatch_round_cooldown_seconds: int = 60
    dispatch_retry_interval_seconds: int = 5
    dispatch_max_retry_interval_seconds: int = 60
    dispatch_candidate_limit: int = 20
    dispatch_recovery_interval_seconds: int = 10
    offer_expiration_check_interval_seconds: int = 1
    outbox_poll_interval_seconds: int = 1
    outbox_batch_size: int = 100

    ai_support_enabled: bool = True
    llm_provider: str = "nvidia"
    llm_base_url: str = Field(
        default="https://integrate.api.nvidia.com/v1",
        validation_alias=AliasChoices("LLM_BASE_URL", "NVIDIA_BASE_URL"),
    )
    nvidia_api_key: SecretStr = Field(
        default=SecretStr(""),
        validation_alias=AliasChoices("NVIDIA_API_KEY", "LLM_API_KEY"),
    )
    llm_model: str = ""
    nvidia_model: str = ""

    @model_validator(mode="after")
    def resolve_configuration(self):
        import re
        for value in (self.llm_model, self.nvidia_model):
            model = value.strip()
            if (re.fullmatch(r"[\w.-]+(?:/[\w.-]+)*", model)
                    and not re.search(r"your[-_]|placeholder|^model$|change[-_]?me|replace", model, re.I)):
                self.llm_model = model
                break
        else:
            self.llm_model = ""
        if self.service_role not in ("worker", "api"):
            raise ValueError("Invalid service role")
        if self.service_role == "api" and not (self.jwt_secret_key and self.payment_webhook_secret):
            raise ValueError("JWT and webhook secrets are required by the API")
        if self.environment.strip().lower() in ("production", "prod"):
            from urllib.parse import urlsplit
            broker_secret = (urlsplit(self.celery_broker_url).password if self.celery_broker_url
                             else self.rabbitmq_password)
            secrets = [self.postgres_password, broker_secret or ""]
            if self.service_role == "api":
                secrets.extend([self.jwt_secret_key, self.payment_webhook_secret])
            if self.enable_eval_endpoints or any(len(v.strip()) < 16 or re.search(
                r"replace|change.?me|example|isolated|placeholder|tomato_test", v, re.I) for v in secrets):
                raise ValueError("Production requires private service credentials and disabled evaluation routes")
            if len(set(secrets)) != len(secrets):
                raise ValueError("Production requires distinct secrets")
        return self
    llm_temperature: float = Field(default=0, ge=0, le=2)
    llm_timeout_seconds: float = Field(default=10, gt=0, le=120)
    llm_max_retries: int = Field(default=1, ge=0, le=3)
    llm_max_tool_rounds: int = Field(default=3, ge=1, le=6)
    llm_max_output_tokens: int = Field(default=300, ge=1, le=4096)
    support_fallback_enabled: bool = True
    enable_order_batching: bool = False
    enable_surge_aware_dispatch: bool = False
    enable_distributed_rate_limiting: bool = False
    rate_limit_auth_per_minute: int = 10
    rate_limit_order_per_minute: int = 30
    rate_limit_location_per_minute: int = 60
    rate_limit_support_per_minute: int = 10
    rate_limit_general_per_minute: PositiveInt = 120
    rate_limit_webhook_per_minute: PositiveInt = 600
    rate_limit_window_seconds: int = 60
    batching_pickup_radius_km: float = 2.0
    batching_destination_radius_km: float = 3.0
    batching_max_detour_km: float = 5.0
    batching_max_added_delay_minutes: float = 15.0
    surge_zone_grid_degrees: float = 0.05
    surge_high_pressure_threshold: float = 2.0
    surge_critical_pressure_threshold: float = 4.0
    surge_priority_weight: float = 0.25
    support_max_question_length: PositiveInt = 500
    restaurant_acceptance_sla_minutes: PositiveInt = 5
    restaurant_preparation_sla_minutes: PositiveInt = 25
    rider_assignment_sla_minutes: PositiveInt = 5
    rider_pickup_sla_minutes: PositiveInt = 10
    delivery_sla_minutes: PositiveInt = 30
    delay_medium_threshold_minutes: PositiveInt = 10
    delay_high_threshold_minutes: PositiveInt = 20

    @model_validator(mode="after")
    def validate_delay_bounds(self):
        if self.delay_medium_threshold_minutes >= self.delay_high_threshold_minutes:
            raise ValueError("Medium delay threshold must be below high")
        return self

    tracking_heartbeat_seconds: PositiveFloat = 15
    tracking_reconnect_milliseconds: PositiveInt = 3000
    tracking_reconcile_interval_seconds: PositiveFloat = 10
    tracking_auth_recheck_seconds: PositiveFloat = 30
    tracking_client_queue_size: PositiveInt = 50
    tracking_event_max_bytes: int = Field(default=16384, ge=1024)
    tracking_send_timeout_seconds: PositiveFloat = 10
    eta_default_speed_kmph: PositiveFloat = 20
    eta_min_speed_kmph: PositiveFloat = 5
    eta_max_speed_kmph: PositiveFloat = 60
    eta_road_distance_factor: PositiveFloat = 1.3
    eta_pickup_buffer_minutes: float = Field(default=2, ge=0)
    eta_smoothing_factor: float = Field(default=.3, ge=0, le=1)
    eta_max_location_age_seconds: PositiveFloat = 60

    @model_validator(mode="after")
    def validate_eta(self):
        if not self.eta_min_speed_kmph <= self.eta_default_speed_kmph <= self.eta_max_speed_kmph:
            raise ValueError("Default ETA speed must lie within the speed bounds")
        return self

    @property
    def broker_url(self) -> str:
        if self.celery_broker_url:
            return self.celery_broker_url
        user, password, vhost = (quote(value, safe="") for value in (
            self.rabbitmq_user, self.rabbitmq_password, self.rabbitmq_vhost
        ))
        return f"amqp://{user}:{password}@{self.rabbitmq_host}:{self.rabbitmq_port}/{vhost}"

    @model_validator(mode="after")
    def validate_dispatch(self):
        if not self.celery_broker_url and (not self.rabbitmq_password or self.rabbitmq_user in ("", "guest")):
            raise ValueError("Set dedicated RabbitMQ credentials")
        if not 0 < self.dispatch_search_radius_km <= self.dispatch_max_radius_km <= self.rider_max_search_radius_km:
            raise ValueError("Invalid dispatch search radius range")
        if self.dispatch_radius_increment_km <= 0 or self.dispatch_candidate_limit > 100:
            raise ValueError("Invalid dispatch search increment or candidate limit")
        if self.dispatch_retry_interval_seconds > self.dispatch_max_retry_interval_seconds:
            raise ValueError("Retry interval exceeds maximum")
        return self

    @field_validator("redis_port", "rabbitmq_port", "db_port")
    @classmethod
    def validate_port(cls, value: int) -> int:
        if not 1 <= value <= 65535:
            raise ValueError("Invalid port")
        return value

    @field_validator("jwt_secret_key")
    @classmethod
    def validate_jwt_secret_key(cls, value: str) -> str:
        cleaned = value.strip()
        return cleaned

    @field_validator("payment_webhook_secret")
    @classmethod
    def validate_payment_webhook_secret(cls, value: str) -> str:
        cleaned = value.strip()
        return cleaned

    @field_validator("payment_webhook_tolerance_seconds")
    @classmethod
    def validate_tolerance(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("PAYMENT_WEBHOOK_TOLERANCE_SECONDS must be positive")
        return value

    @field_validator(
        "redis_port",
        "redis_max_connections",
        "redis_socket_timeout_seconds",
        "redis_connect_timeout_seconds",
        "rider_location_ttl_seconds",
        "rider_location_update_interval_seconds",
        "rider_search_limit",
        "rider_cleanup_interval_seconds",
        "rabbitmq_port",
        "celery_worker_concurrency",
        "celery_worker_prefetch_multiplier",
        "dispatch_offer_timeout_seconds",
        "dispatch_round_cooldown_seconds",
        "dispatch_retry_interval_seconds",
        "dispatch_max_retry_interval_seconds",
        "dispatch_candidate_limit",
        "dispatch_recovery_interval_seconds",
        "offer_expiration_check_interval_seconds",
        "outbox_poll_interval_seconds",
        "outbox_batch_size",
    )
    @classmethod
    def validate_positive_ints(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("Configuration value must be positive")
        return value

    @field_validator("rider_search_radius_km", "rider_max_search_radius_km")
    @classmethod
    def validate_positive_floats(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("Search radius must be positive")
        return value


settings = Settings()
