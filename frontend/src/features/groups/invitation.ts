const KEY = 'twiggy_group_invitation';
const VALID_INVITATION = /^[A-Za-z0-9_-]{43}$/;

export function validInvitation(value: string | null): string | null {
  return value !== null && VALID_INVITATION.test(value) ? value : null;
}

export function pendingInvitation(): string | null {
  try {
    return validInvitation(sessionStorage.getItem(KEY));
  } catch {
    return null;
  }
}

export function saveInvitation(value: string | null) {
  try {
    if (value) sessionStorage.setItem(KEY, value);
    else sessionStorage.removeItem(KEY);
  } catch {
    // The original link can be reopened after sign-in when storage is restricted.
  }
}
