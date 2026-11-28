import APIClient from '../../functions/APIClient';

export type AutoDownloadType = {
  /** May the scheduler start a download run on its own? */
  enabled: boolean;
  /** Task id dispatched by the last enabling PUT, when there was one. */
  started_task?: string | null;
};

/**
 * The scheduler switch, on its own endpoint.
 *
 * Deliberately not read out of the appsettings blob: this is polled from the Downloads
 * page, and pulling the whole config to read one boolean is both slower and makes the
 * switch look stale whenever anything else writes a setting.
 */
const loadAutoDownload = async () => {
  return APIClient<AutoDownloadType>('/api/download/auto/');
};

export default loadAutoDownload;
