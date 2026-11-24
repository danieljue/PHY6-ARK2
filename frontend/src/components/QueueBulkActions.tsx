import { useState } from 'react';

import type { DownloadQueueStatus } from '../api/actions/updateDownloadQueueByFilter';
import { QUEUE_UI_TIPS } from '../configuration/constants/QueueUiTips';
import Button from './Button';

export interface QueueBulkActionsProps {
  /** Which rows the actions apply to: pending rows or ignored rows. */
  statusFilter: 'pending' | 'ignore';
  vidType: string | null;
  channelName: string | null;
  error: string | null;
  page: number;
  pageSize: number;
  movePending: boolean;
  moveNotice: string | null;
  onBulkStatusUpdate: (status: DownloadQueueStatus) => void;
  onMovePageToTop: () => void;
  /** Delete every row matching the filters. Resolves when the list is refetched. */
  onForget: () => Promise<void>;
}

/**
 * The bulk-action row for the queue.
 *
 * Every button here acts on the whole filtered set, not the visible page, so the
 * caption spells out the filter that is in force. Forget keeps its confirm step
 * locally: it is the one action that cannot be undone from inside the page.
 */
const QueueBulkActions = ({
  statusFilter,
  vidType,
  channelName,
  error,
  page,
  pageSize,
  movePending,
  moveNotice,
  onBulkStatusUpdate,
  onMovePageToTop,
  onForget,
}: QueueBulkActionsProps) => {
  const [showDeleteConfirm, setShowDeleteConfirm] = useState(false);
  const showIgnored = statusFilter === 'ignore';

  return (
    <div className="settings-group">
      <h3>Bulk actions</h3>
      <p>
        Applied filtered by status <i>'{statusFilter}'</i>
        {vidType && (
          <span>
            {' '}
            and by type: <i>'{vidType}'</i>
          </span>
        )}
        {channelName && (
          <span>
            {' '}
            and by channel: <i>'{channelName}'</i>
          </span>
        )}
        {error && (
          <span>
            {' '}
            and by error state: <i>'{error}'</i>
          </span>
        )}
      </p>
      <div>
        {showIgnored ? (
          <div className="button-box">
            <Button onClick={() => onBulkStatusUpdate('pending')} title={QUEUE_UI_TIPS.addToQueue}>
              Add to Queue
            </Button>
          </div>
        ) : (
          <div className="button-box">
            <Button onClick={() => onBulkStatusUpdate('ignore')} title={QUEUE_UI_TIPS.ignore}>
              Ignore
            </Button>
            <Button
              onClick={() => onBulkStatusUpdate('priority')}
              title={QUEUE_UI_TIPS.downloadNow}
            >
              Download Now
            </Button>
            <Button
              onClick={onMovePageToTop}
              disabled={movePending}
              title={QUEUE_UI_TIPS.movePage(pageSize, page)}
            >
              {movePending ? 'Moving\u2026' : `Move page ${page} to top`}
            </Button>
            <Button
              onClick={() => onBulkStatusUpdate('clear_error')}
              title={QUEUE_UI_TIPS.clearErrors}
            >
              Clear Errors
            </Button>
          </div>
        )}
      </div>
      {moveNotice && (
        <p className="queue-page-move-notice" role="status">
          {moveNotice}
        </p>
      )}
      <div className="button-box">
        {showDeleteConfirm ? (
          <>
            <Button
              className="danger-button"
              onClick={async () => {
                await onForget();
                setShowDeleteConfirm(false);
              }}
            >
              Confirm
            </Button>
            <Button onClick={() => setShowDeleteConfirm(false)}>Cancel</Button>
          </>
        ) : (
          <Button
            onClick={() => setShowDeleteConfirm(!showDeleteConfirm)}
            title={QUEUE_UI_TIPS.forget}
          >
            Forget
          </Button>
        )}
      </div>
    </div>
  );
};

export default QueueBulkActions;
