# Service configuration and credentials

The current development PostgreSQL credential was neither changed nor tested against a running development database. The application rejects short, repeated or recognized example secrets in production, and rejects production evaluation routes. Database and broker values remain mandatory for the backend. API processes require JWT and payment secrets, while worker processes receive SERVICE_ROLE=worker and cannot start the FastAPI lifespan. Use distinct high-entropy values generated and retained in a secret manager, with separate test and production identities. A length check alone does not guarantee strength.

Compose resolves the shared developer file for the API only. PostgreSQL receives explicit database variables. RabbitMQ uses its own configuration. Worker and scheduler configuration uses an explicit allowlist and excludes the provider, JWT and payment secrets. The simulator uses database audit and webhook variables without model credentials. Test containers mount only the required source trees. Dockerfile does not copy .env and both ignore files exclude it. A filtered inspection of the merged evaluation configuration returned only api for NVIDIA_API_KEY. All Compose definitions validated. No cloud or existing development deployment was changed.

## Future production rotation

1. Confirm backups and restoration in a separate environment. Identify the current database principal and grants privately.
2. Provision a separate least-privilege application identity with equivalent required grants. Store a new random secret in the deployment secret manager. Keep migration credentials separate.
3. Roll API and worker deployments to the new principal in stages. Monitor database and Redis readiness, worker acknowledgements, invoices, backlog and connection errors.
4. Keep the former principal available for rollback until all old pools drain. Revoke the former credential only after validation. Do not assume changing POSTGRES_PASSWORD on an initialized volume rotates credentials.
5. Rotate JWT, webhook and model credentials independently with provider-specific overlap and revocation procedures. Never paste complete environment dumps into diagnostics.

In production set ENVIRONMENT=production and ENABLE_EVAL_ENDPOINTS=false. Keep Redis inside a private network and supply authentication/TLS through an appropriate private deployment. The development Compose stack is not a hardened production deployment.
