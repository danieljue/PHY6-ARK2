import defaultHeaders from '../configuration/defaultHeaders';
import getApiUrl from '../configuration/getApiUrl';
import getFetchCredentials from '../configuration/getFetchCredentials';
import handleUnauthorized from './handleUnauthorized';
import getCookie from './getCookie';
import { useBackendStore } from '../stores/BackendStore';

export interface ApiClientOptions extends Omit<RequestInit, 'body'> {
  method?: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';
  body?: Record<string, unknown> | string;
}

export interface ApiError {
  status: number;
  message: string;
}

export type ResponseErrorType = {
  error: string;
};

export type ApiResponseType<T> = {
  data?: T;
  error?: ResponseErrorType;
  status: number;
};

/** The server's own explanation of a failed request, when it sent one. */
const readErrorBody = async (response: Response): Promise<string | undefined> => {
  try {
    const body = await response.json();
    const message = body?.detail ?? body?.error ?? body?.message;

    return typeof message === 'string' && message !== '' ? message : undefined;
  } catch {
    // An empty or non-JSON error body is still an error; it just cannot explain itself.
    return undefined;
  }
};

/**
 * True when a 403 means the session itself is gone.
 *
 * DRF answers 401 when an authenticator advertises a challenge and 403 when it does
 * not, so session authentication reports "Authentication credentials were not
 * provided." as a 403. That is expiry wearing a permission status and must end the
 * session. A CSRF failure or a non-admin denial is not expiry: the session is fine,
 * the request was refused, and the reader needs to be told which.
 */
const isSessionInvalid = (serverMessage?: string): boolean => {
  if (!serverMessage) {
    return false;
  }

  return /authentication credentials were not provided|not authenticated/i.test(serverMessage);
};

const describeForbidden = (serverMessage?: string): string => {
  if (!serverMessage) {
    return 'You do not have permission to do that.';
  }

  if (/csrf/i.test(serverMessage)) {
    return 'The archive rejected the request because its security token is stale. Reload the page and try again.';
  }

  return serverMessage;
};

const APIClient = async <T>(
  endpoint: string,
  { method = 'GET', body, headers = {}, ...options }: ApiClientOptions = {},
): Promise<ApiResponseType<T>> => {
  const apiUrl = getApiUrl();
  const csrfToken = getCookie('csrftoken');

  const response = await fetch(`${apiUrl}${endpoint}`, {
    method,
    headers: {
      ...defaultHeaders,
      ...(csrfToken ? { 'X-CSRFToken': csrfToken } : {}),
      ...headers,
    },
    credentials: getFetchCredentials(),
    body: body ? JSON.stringify(body) : undefined,
    ...options,
  });

  const backendTimestamp = response.headers.get('X-Start-Timestamp');
  if (backendTimestamp) {
    const { setStartTimestamp } = useBackendStore.getState();
    setStartTimestamp(backendTimestamp);
  }

  // Handle common errors
  if (response.status === 400) {
    const data = await response.json();
    throw {
      status: response.status,
      message: data?.message || data?.error || 'An error occurred while processing the request.',
    } as ApiError;
  }

  if (response.status === 401) {
    handleUnauthorized();
    throw new Error('Unauthorized: Redirecting to login.');
  }

  if (response.status === 403) {
    const serverMessage = await readErrorBody(response);

    if (isSessionInvalid(serverMessage)) {
      handleUnauthorized();
      throw new Error('Unauthorized: Redirecting to login.');
    }

    // Not expiry: the caller owns the message, so the failure is shown where the action
    // was taken instead of leaving the page for the login screen.
    throw {
      status: response.status,
      message: describeForbidden(serverMessage),
    } as ApiError;
  }

  // expected empty response
  if (response.status === 204) {
    return {
      data: undefined,
      error: undefined,
      status: response.status,
    };
  }

  // Try parsing response data
  try {
    const responseJson = await response.json();

    const hasErrorMessage = responseJson.error;

    return {
      data: !hasErrorMessage ? responseJson : undefined,
      error: hasErrorMessage ? responseJson : undefined,
      status: response.status,
    };
  } catch (error) {
    console.error(`error fetching data: ${error}`);

    return {
      data: undefined,
      error: {
        error: `error fetching data: ${error}`,
      },
      status: response.status,
    };
  }
};

export default APIClient;
