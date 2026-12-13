import type { ApiClientError } from '../api/ApiClient';
import type { QueueEntry } from './types';

export interface UploadDescription {
  /** One line: where this recording is up to. */
  status: string;
  /** Why it's there, or what to do about it; null when there's nothing to add. */
  detail: string | null;
}

const TRANSCRIPT_SAFE = 'The transcript is saved on the computer.';

/**
 * Plain-words status for a queued recording on the Uploads screen. Built only from
 * the entry's error *kind* and HTTP status, never its raw `lastError`, which can
 * quote the backend's response body.
 */
export function describeUpload(
  entry: QueueEntry,
  activeId: string | null,
  now: number = Date.now(),
): UploadDescription {
  if (entry.id === activeId) return { status: 'Uploading…', detail: null };
  const description = describeWaiting(entry);
  if (!entry.lastAttemptAt) return description;
  // So a recording that keeps retrying visibly isn't stuck.
  const tried = `Last tried ${ago(Date.parse(entry.lastAttemptAt), now)}.`;
  const { detail } = description;
  if (!detail) return { ...description, detail: tried };
  return { ...description, detail: `${detail}${detail.endsWith('.') ? '' : '.'} ${tried}` };
}

function ago(then: number, now: number): string {
  const minutes = Math.floor((now - then) / 60_000);
  if (!(minutes >= 1)) return 'just now';
  if (minutes < 60) return `${minutes} min ago`;
  return `${Math.floor(minutes / 60)} h ago`;
}

function describeWaiting(entry: QueueEntry): UploadDescription {

  if (entry.lastErrorKind === 'unreachable' && !entry.failed) {
    return {
      status: "Can't reach the backend — retrying automatically",
      detail: 'Check the address in Settings and that the computer is on.',
    };
  }

  const reason = failureReason(entry);
  const tries = `${entry.attempts} ${entry.attempts === 1 ? 'try' : 'tries'}`;

  if (entry.stage === 'note') {
    if (entry.failed) {
      return {
        status: `Notes failed after ${tries}`,
        detail: reason ? `${reason}. ${TRANSCRIPT_SAFE}` : TRANSCRIPT_SAFE,
      };
    }
    return { status: 'Uploaded — notes still generating', detail: TRANSCRIPT_SAFE };
  }

  if (entry.failed && entry.lastErrorKind === 'backend' && entry.lastStatus === 422) {
    return {
      status: 'No speech heard in this recording',
      detail: "Check the microphone wasn't covered or muted, then Retry or Discard.",
    };
  }
  if (entry.failed) return { status: `Upload failed after ${tries}`, detail: reason };
  if (entry.attempts > 0) {
    return {
      status: `Waiting to retry (tried ${entry.attempts} ${entry.attempts === 1 ? 'time' : 'times'})`,
      detail: reason,
    };
  }
  return { status: 'Waiting to upload', detail: null };
}

function failureReason(entry: QueueEntry): string | null {
  if (entry.lastErrorKind === 'other') return "Couldn't read the recording on this phone";
  if (entry.lastErrorKind !== 'backend') return null;
  const status = entry.lastStatus;
  if (status === 401 || status === 403) return `API key rejected (${status}) — check Settings`;
  if (status === 404) return `Backend out of date (${status}) — update it on the computer`;
  // A service that is merely busy: the queue is already retrying, so this says which kind of
  // busy rather than a number. A used-up daily quota is the one that must not imply waiting
  // a moment would help.
  const busy = entry.lastReason ? BUSY_DETAILS[entry.lastReason] : undefined;
  if (status === 503 && busy) return busy;
  return status === undefined ? 'Backend error' : `Backend error (${status})`;
}

const BUSY_DETAILS: Record<string, string> = {
  rate_limited: 'The AI service received too many requests — retrying automatically',
  quota_exhausted:
    "The clinic's AI account has used up today's requests — it resets at midnight Pacific time",
  overloaded: 'The AI service is busy — retrying automatically',
};

// Used when the backend answered 503 but sent no Retry-After (an older build). 60s is the
// per-minute window's upper bound, so waiting it out always clears a rate limit; a 5xx is
// capacity rather than a quota and usually clears sooner.
const DEFAULT_WAIT_SECONDS: Record<string, number> = { rate_limited: 60, overloaded: 30 };

/**
 * Plain words for an AI service that refused because it is busy, keyed on the backend's
 * ``reason`` code; null when there is no reason to go on.
 *
 * Built from the status and the `reason` code, never from the error's message, which quotes
 * the response body. The three kinds get three answers because the advice differs: a daily
 * quota does not reset until midnight Pacific, so it must never be told to wait a moment.
 */
export function busyServiceMessage(reason?: string, retryAfter?: number): string | null {
  if (!reason) return null;
  if (reason === 'quota_exhausted') {
    return "This clinic's AI account has used up today's requests. It resets at midnight Pacific time.";
  }
  const seconds = retryAfter ?? DEFAULT_WAIT_SECONDS[reason];
  if (seconds === undefined) return null;
  const what =
    reason === 'rate_limited' ? 'The AI service received too many requests.' : 'The AI service is busy.';
  return `${what} Try again in about ${seconds} seconds.`;
}

/** A failure as the vet should read it, for the screens that interpolate one into a line. */
export function describeApiError(error: unknown): string {
  const busy =
    (error as ApiClientError)?.status === 503
      ? busyServiceMessage((error as ApiClientError).reason, (error as ApiClientError).retryAfter)
      : null;
  if (busy) return busy;
  return error instanceof Error ? error.message : String(error);
}
