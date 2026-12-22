import { ApiError } from "./api";

/** How soon to ask again after the server couldn't be reached. */
export const RETRY_LOST_MS = 5000;

/** The last try failed because the server couldn't be reached or answered (no connection, a 502
 *  while it is busy), so asking again may work. A "no" (4xx: signed out, not found) is final. */
export function lostTouch(error: unknown): boolean {
  return !!error && !(error instanceof ApiError && error.status < 500);
}

type Asked<T> = { state: { data: T | undefined; error: Error | null } };

/** A query's refetchInterval: every `ms` while `busy` (a build is running), and after a lost
 *  connection until the server answers again, also when nothing is running any more. Without the
 *  second part, one failed refresh of a finished report left "Retrying…" on screen for good. */
export function pollWhile<T>(busy: (data: T | undefined) => boolean, ms: number) {
  return (q: Asked<T>): number | false => {
    if (busy(q.state.data)) return ms;
    return lostTouch(q.state.error) ? RETRY_LOST_MS : false;
  };
}
