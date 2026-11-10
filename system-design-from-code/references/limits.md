# Common default limits to verify

These are starting points for Stage 3, not facts to copy into a report. Providers change limits, accounts get different quotas, and many are adjustable. Before using one, confirm it in the provider's current documentation or the user's own config, and record the URL and the date you checked.

| Component | Default limit | Notes |
|---|---|---|
| PostgreSQL `max_connections` | 100 | Server default. Managed services set their own. |
| Amazon RDS for PostgreSQL `max_connections` | `LEAST({DBInstanceClassMemory/9531392}, 5000)` | Depends on instance memory. |
| MySQL `max_connections` | 151 | Server default. |
| AWS Lambda concurrent executions | 1,000 per region | Account-level; new accounts may get less. Adjustable. |
| Amazon API Gateway (REST) throttle | 10,000 rps steady, 5,000 burst | Per account per region. Adjustable. |
| Amazon SQS FIFO throughput | 300 messages/s per API action, 3,000 with batching | High-throughput mode raises this. Standard queues are nearly unlimited. |
| DynamoDB per partition | 3,000 RCU and 1,000 WCU | Hot keys hit this before table limits. |
| Linux ephemeral port range | 32768 to 60999 (about 28,000 ports) | Limits outbound connections to one destination IP and port. |
| Redis | Single-threaded command execution | Throughput depends on command mix; measure, do not assume. |
| Cloud Functions for Firebase (2nd gen) timeout | HTTP up to 3,600 s; scheduled and task queue up to 1,800 s; other event-driven up to 540 s | Per the Firebase "manage functions" docs. The code's `timeoutSeconds` is the real limit until changed. |
| AWS Lambda timeout | 900 s maximum | Batch jobs beyond this need Step Functions, SQS fan-out, or a container task. |
| Cloud Logging log entry | 256 KiB per entry | Matters when a job logs its whole run summary in one entry. |
| Gmail sending (consumer account) | About 500 messages per day | Google support page "Gmail sending limits". |
| Google Workspace sending | 2,000 messages per day per user | Lower for trial accounts. |
| Amazon SES sandbox | 200 messages per 24 hours, 1 per second | Production access raises this; request it before cutting over. |

For anything not listed, search the provider's documentation for "quotas" or "limits" for that service, and record the source.
