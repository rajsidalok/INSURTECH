"""Source-system simulators for the INSURTECH practice platform.

Each module simulates one upstream system the data platform ingests from:

- policy_admin     -> writes to PostgreSQL (captured by Debezium CDC)
- claims_app       -> writes to MongoDB (captured by change streams CDC)
- telematics       -> puts device events on Kinesis
- payment_gateway  -> sends signed webhooks (API Gateway -> Kinesis)
- bordereaux       -> drops broker files into the S3 landing zone

Streaming generators route events through `chaos.ChaosBuffer` so out-of-order,
late and duplicate delivery happen on purpose and in measurable amounts.
"""
