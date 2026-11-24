import { QUEUE_SORT_HELP } from '../configuration/constants/QueueSorts';
import { QUEUE_UI_TIPS } from '../configuration/constants/QueueUiTips';

/**
 * The caption under the sort control.
 *
 * It exists to answer one question an operator has when reordering the queue:
 * does this change what gets downloaded, or only what I am looking at? So every
 * order is labelled either "Live order" or "View only".
 */
const SortHelpLine = ({ sortKey }: { sortKey: string }) => {
  const help = QUEUE_SORT_HELP[sortKey];
  if (!help) return null;
  return (
    <p
      className="queue-sort-help"
      title={QUEUE_UI_TIPS.sortHelp}
      style={{ margin: '0 0 12px', fontSize: '0.85rem', opacity: 0.75 }}
    >
      <b>{help.live ? 'Live order' : 'View only'}</b>
      {': '}
      {help.help}
      {help.live ? null : <i> (download order unchanged)</i>}
    </p>
  );
};

export default SortHelpLine;
