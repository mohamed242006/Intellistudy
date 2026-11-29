/**
 * Every /api/v1/* request: streamed to the FastAPI backend by lib/server/api-proxy.ts (Sprint 1, S1-01..S1-04).
 * Replaces the next.config.ts rewrite. Never cached; runs in the Node.js runtime (streaming request bodies).
 */
import { backendOrigin, proxy } from "@/lib/server/api-proxy";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const ORIGIN = backendOrigin();
const handle = (request: Request): Promise<Response> => proxy(request, ORIGIN);

export { handle as DELETE, handle as GET, handle as HEAD, handle as PATCH, handle as POST, handle as PUT };
