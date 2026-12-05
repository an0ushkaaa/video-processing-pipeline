# Things to verify

- [ ] SeaweedFS replaces MinIO (MinIO repo archived Apr 2026, no images published). Confirm you are happy with this stack change and update README/resume wording later (phase 1)
- [ ] SeaweedFS has no MinIO-style console. Browse files at http://localhost:8888 (filer UI) and cluster status at http://localhost:9333; check these open in your browser (phase 1)
- [ ] Host ports default to 5433 (Postgres) and 6380 (Redis) because 5432/6379 were taken by another project's containers. Change POSTGRES_HOST_PORT / REDIS_HOST_PORT in .env if you want different ones (phase 1)
- [ ] Image tags are pinned by version, not by digest: postgres:17.12-alpine, redis:8.6.9-alpine, chrislusf/seaweedfs:4.56 (phase 1)
- [ ] Placeholder credentials (change-me) are fine locally only; use real values in .env and never commit it (phase 1)
- [ ] The healthcheck for SeaweedFS only checks the master (port 9333), not the S3 port (8333) (phase 1)
- [ ] Bucket-init job detects "already exists" by matching text in the weed shell output; a SeaweedFS upgrade could change that wording (phase 1)
