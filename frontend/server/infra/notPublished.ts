// A view whose data has not been published yet (first sync after a fresh database, or a failed publication upstream).
// Served as 503 with {error, not_published: true} so pages show an explanation instead of a raw ENOENT/500.
export class NotPublishedError extends Error {
  readonly status = 503
  readonly notPublished = true
}

export function isMissingFile(error: unknown) {
  return (error as NodeJS.ErrnoException | null)?.code === 'ENOENT'
}

// An input that has not been collected yet (first synchronization, or its source has not run): a missing file or
// stored dataset, raised by any route. Classified as not published (503), never as a server error (500).
const NOT_COLLECTED = /\bENOENT\b|dataset not stored|FileNotFoundError|prepared data unavailable|preparation unavailable/

export function isNotCollected(error: unknown) {
  return isMissingFile(error) || (error instanceof Error && NOT_COLLECTED.test(error.message))
}
