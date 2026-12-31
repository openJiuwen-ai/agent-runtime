export type PasswordResetError =
  | 'currentPasswordRequired'
  | 'passwordTooShort'
  | 'passwordMismatch';

export type PasswordResetValidation =
  | { ok: true }
  | { ok: false; error: PasswordResetError };

export const MIN_RESET_PASSWORD_LENGTH = 8;

/** Validate the admin password-reset fields before calling the API. */
export function validatePasswordReset(
  currentPassword: string,
  newPassword: string,
  confirmPassword: string,
): PasswordResetValidation {
  if (!currentPassword) return { ok: false, error: 'currentPasswordRequired' };
  if (newPassword.length < MIN_RESET_PASSWORD_LENGTH) {
    return { ok: false, error: 'passwordTooShort' };
  }
  if (newPassword !== confirmPassword) return { ok: false, error: 'passwordMismatch' };
  return { ok: true };
}
