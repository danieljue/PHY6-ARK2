/**
 * Turn anything the API layer throws into a sentence a person can read.
 *
 * The client throws plain `{status, message}` objects for some statuses and real
 * `Error`s for others, and `fetch` itself rejects with a TypeError when the network
 * is gone. A UI that shows "request failed" for all of them tells the reader nothing
 * about what to do next.
 */
const errorMessage = (error: unknown): string => {
  if (typeof error === 'string' && error !== '') {
    return error;
  }

  if (typeof error === 'object' && error !== null) {
    const { message, error: nested } = error as { message?: unknown; error?: unknown };

    if (typeof message === 'string' && message !== '') {
      return message;
    }

    if (typeof nested === 'string' && nested !== '') {
      return nested;
    }
  }

  return 'the request did not complete';
};

export default errorMessage;
