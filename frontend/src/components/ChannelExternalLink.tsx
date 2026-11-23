type ChannelExternalLinkProps = {
  channelId: string | undefined;
  channelName?: string;
  className?: string;
};

/**
 * Leaves the archive for the channel's page on YouTube, in a new tab.
 *
 * The channel name itself stays an internal `Link` (or plain text when the
 * channel is not indexed), so this has to be its own anchor: nesting anchors is
 * invalid HTML, and an external jump must never be a mis-click away from the
 * local channel page. Render it inline, right after the name it belongs to.
 */
const ChannelExternalLink = ({ channelId, channelName, className }: ChannelExternalLinkProps) => {
  if (!channelId) {
    return null;
  }

  const label = channelName
    ? `Open ${channelName} on YouTube in a new tab`
    : 'Open channel on YouTube in a new tab';

  return (
    <a
      className={className ? `channel-external-link ${className}` : 'channel-external-link'}
      href={`https://www.youtube.com/channel/${channelId}`}
      target="_blank"
      rel="noopener noreferrer"
      title={label}
      aria-label={label}
      onClick={event => {
        event.stopPropagation();
      }}
    >
      <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
        <path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6" />
        <path d="M15 3h6v6" />
        <path d="M10 14 21 3" />
      </svg>
    </a>
  );
};

export default ChannelExternalLink;
