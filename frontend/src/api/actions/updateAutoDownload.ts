import APIClient from '../../functions/APIClient';
import type { AutoDownloadType } from '../loader/loadAutoDownload';

/**
 * Flip the automatic-download switch.
 *
 * Turning it on also starts a run server-side, so the answer carries the dispatched
 * task id: the caller can show "starting" instead of guessing, and a response without
 * one means the worker refused rather than that the page is slow.
 */
const updateAutoDownload = async (enabled: boolean) => {
  return APIClient<AutoDownloadType>('/api/download/auto/', {
    method: 'PUT',
    body: { enabled: enabled },
  });
};

export default updateAutoDownload;
