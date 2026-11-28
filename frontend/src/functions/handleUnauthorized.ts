import logOut from '../api/actions/logOut';
import Routes from '../configuration/routes/RouteList';

let redirecting = false;

/**
 * End the session and send the reader to the login page.
 *
 * Only a genuinely dead session reaches this. A 403 is not one: CSRF failures and
 * non-admin permission denials both answer 403 while the session stays valid, and
 * logging out for them throws away the reader's place for a permission problem.
 */
const handleUnauthorized = () => {
  // One redirect at a time: the logout request goes through the same client, so a
  // failing logout must not bounce back in here and recurse.
  if (redirecting) {
    return;
  }

  redirecting = true;

  // Best effort. The session is unusable either way, so a failed logout must not
  // hold up the redirect, and it must not become an unhandled rejection.
  logOut().catch(() => undefined);

  window.location.href = Routes.Login;
};

export default handleUnauthorized;
