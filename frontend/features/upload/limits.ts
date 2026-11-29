/**
 * Upload size limits, shared by the client-side checks and the /api/v1 proxy (no imports, so next.config.ts can load
 * the proxy module that imports this one).
 *
 * MAX_UPLOAD_BYTES mirrors the backend's per-file limit, backend/app/core/config.py `max_upload_bytes` (UPL-02, approved
 * 100 MB). The backend is authoritative and answers 413 `file_too_large` above it.
 *
 * PROXY_BODY_LIMIT_BYTES is the largest upload body the /api/v1 proxy (lib/server/api-proxy.ts) accepts: the frontend
 * sends one file per request, so one file plus room for the multipart framing (the backend allows the same 1 MiB of
 * framing in api/v1/documents.py). The proxy streams the body; it never holds a copy (Sprint 1, S1-02).
 */
export const MAX_UPLOAD_BYTES = 100 * 1024 * 1024;
export const MULTIPART_HEADROOM_BYTES = 1024 * 1024;
export const PROXY_BODY_LIMIT_BYTES = MAX_UPLOAD_BYTES + MULTIPART_HEADROOM_BYTES;

/** "100 MB", for copy. Binary megabytes, as the backend counts them. */
export const MAX_UPLOAD_LABEL = `${MAX_UPLOAD_BYTES / (1024 * 1024)} MB`;
