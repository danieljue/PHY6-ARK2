import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import APIClient from './APIClient';
import handleUnauthorized from './handleUnauthorized';

vi.mock('./handleUnauthorized', () => ({ default: vi.fn() }));

const mockedUnauthorized = vi.mocked(handleUnauthorized);

const respondWith = (status: number, body?: unknown) => {
  const json = body === undefined ? vi.fn().mockRejectedValue(new Error('no body')) : vi.fn();

  if (body !== undefined) {
    json.mockResolvedValue(body);
  }

  vi.stubGlobal(
    'fetch',
    vi.fn().mockResolvedValue({
      status,
      headers: new Headers(),
      json,
    }),
  );
};

/**
 * A refusal is not always an expiry.
 *
 * The archive answers 401 for a dead session, but it also answers 403 for a CSRF failure
 * and for a non-admin permission denial -- and DRF reports "Authentication credentials
 * were not provided." as a 403 too, because its session authenticator sends no challenge.
 * Only the last of those is expiry. Treating all of them as expiry logged the reader out
 * of a perfectly good session in the middle of a settings change.
 */
describe('APIClient session handling', () => {
  beforeEach(() => {
    mockedUnauthorized.mockReset();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('ends the session on a 401', async () => {
    respondWith(401, { detail: 'Authentication credentials were not provided.' });

    await expect(APIClient('/api/video/abc/')).rejects.toThrow(/unauthorized/i);
    expect(mockedUnauthorized).toHaveBeenCalledTimes(1);
  });

  it('ends the session when a 403 says the credentials are missing', async () => {
    respondWith(403, { detail: 'Authentication credentials were not provided.' });

    await expect(APIClient('/api/video/abc/')).rejects.toThrow(/unauthorized/i);
    expect(mockedUnauthorized).toHaveBeenCalledTimes(1);
  });

  it('keeps the session on a non-admin permission denial and names the permission', async () => {
    respondWith(403, { detail: 'You do not have permission to perform this action.' });

    await expect(
      APIClient('/api/appsettings/config/', { method: 'POST', body: {} }),
    ).rejects.toMatchObject({ status: 403, message: /permission/i });

    expect(mockedUnauthorized).not.toHaveBeenCalled();
  });

  it('keeps the session on a CSRF failure and explains it instead of logging out', async () => {
    respondWith(403, { detail: 'CSRF Failed: CSRF token missing.' });

    await expect(
      APIClient('/api/appsettings/config/', { method: 'POST', body: {} }),
    ).rejects.toMatchObject({ status: 403, message: /security token/i });

    expect(mockedUnauthorized).not.toHaveBeenCalled();
  });

  it('keeps the session on a 403 with no explanation but still gives the reader one', async () => {
    respondWith(403);

    await expect(APIClient('/api/video/abc/')).rejects.toMatchObject({
      status: 403,
      message: /do not have permission/i,
    });

    expect(mockedUnauthorized).not.toHaveBeenCalled();
  });

  it('passes a failure body through as an error instead of data', async () => {
    respondWith(409, { error: 'this video already has a caption track' });

    await expect(APIClient('/api/transcribe/', { method: 'POST' })).resolves.toMatchObject({
      status: 409,
      data: undefined,
      error: { error: 'this video already has a caption track' },
    });

    expect(mockedUnauthorized).not.toHaveBeenCalled();
  });
});
