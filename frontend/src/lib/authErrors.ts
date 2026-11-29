/** Human messages for Supabase Auth error codes (https://supabase.com/docs/guides/auth/debugging/error-codes). */
import { ApiError } from './api'
import { translate } from './i18n'

export const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/

export interface AuthErrorInfo {
  code: string | null
  message: string
}

const MESSAGES: Record<string, string> = {
  get invalid_credentials() { return translate('lib.authErrors.thatEmailAndPasswordDont') },
  get email_not_confirmed() { return translate('lib.authErrors.confirmYourEmailFirstWe') },
  get otp_expired() { return translate('lib.authErrors.thatCodeIsWrongOr') },
  get over_email_send_rate_limit() { return translate('lib.authErrors.weveSentALotOf') },
  get over_request_rate_limit() { return translate('lib.authErrors.tooManyAttemptsWaitA') },
  get user_already_exists() { return translate('lib.authErrors.anAccountWithThisEmail') },
  get email_exists() { return translate('lib.authErrors.anAccountWithThisEmail') },
  get weak_password() { return translate('lib.authErrors.thatPasswordIsTooEasy') },
  get email_address_invalid() { return translate('lib.authErrors.enterAValidEmailAddress') },
  get validation_failed() { return translate('lib.authErrors.checkTheEmailAddressAnd') },
  get email_address_not_authorized() { return translate('lib.authErrors.weCantSendEmailTo') },
  get signup_disabled() { return translate('lib.authErrors.newSignUpsAreTurned') },
  get email_provider_disabled() { return translate('lib.authErrors.signingInWithEmailIs') },
  get otp_disabled() { return translate('lib.authErrors.theresNoAccountWithThat') },
  get user_not_found() { return translate('lib.authErrors.theresNoAccountWithThat') },
  get user_banned() { return translate('lib.authErrors.thisAccountIsSuspendedContact') },
  get mfa_verification_failed() { return translate('lib.authErrors.thatCodeIsntRightCodes') },
  get mfa_verification_rejected() { return translate('lib.authErrors.thatCodeWasRejectedEnter') },
  get mfa_challenge_expired() { return translate('lib.authErrors.thatTookALittleToo') },
  get mfa_factor_not_found() { return translate('lib.authErrors.thatAuthenticatorWasRemovedReload') },
  get mfa_factor_name_conflict() { return translate('lib.authErrors.youAlreadyHaveAnAuthenticator') },
  get too_many_enrolled_mfa_factors() { return translate('lib.authErrors.youHaveReachedTheMaximum') },
  get mfa_totp_enroll_not_enabled() { return translate('lib.authErrors.authenticatorAppsAreNotEnabled') },
  get mfa_totp_verify_not_enabled() { return translate('lib.authErrors.authenticatorAppsAreNotEnabled') },
  get insufficient_aal() { return translate('lib.authErrors.enterYourAuthenticatorCodeTo') },
  get same_password() { return translate('lib.authErrors.chooseAPasswordThatsDifferent') },
  get reauthentication_needed() { return translate('lib.authErrors.forYourSecurityConfirmIts') },
  get reauth_nonce_missing() { return translate('lib.authErrors.forYourSecurityConfirmIts') },
  get reauthentication_not_valid() { return translate('lib.authErrors.thatConfirmationCodeIsWrong') },
  get session_not_found() { return translate('lib.authErrors.yourSessionHasEndedPlease') },
  get session_expired() { return translate('lib.authErrors.yourSessionHasExpiredPlease') },
  get refresh_token_not_found() { return translate('lib.authErrors.yourSessionHasEndedPlease') },
  get refresh_token_already_used() { return translate('lib.authErrors.yourSessionHasEndedPlease') },
  get request_timeout() { return translate('lib.authErrors.theRequestTimedOutTry') },
  get captcha_failed() { return translate('lib.authErrors.theSecurityCheckFailedReload') },
}

function codeOf(e: unknown): string | null {
  if (e && typeof e === 'object' && 'code' in e && typeof (e as { code: unknown }).code === 'string') return (e as { code: string }).code
  return null
}

export function authError(e: unknown): AuthErrorInfo {
  const code = codeOf(e)
  if (code && MESSAGES[code]) return { code, message: MESSAGES[code] }
  const status = e && typeof e === 'object' && 'status' in e ? (e as { status: unknown }).status : undefined
  const msg = e instanceof Error ? e.message : typeof e === 'string' ? e : ''
  if (e instanceof ApiError) return { code: e.code ?? null, message: e.message }
  if (status === 0 || /fetch|network/i.test(msg)) return { code: 'network', message: translate('lib.authErrors.weCouldntReachTheSign') }
  if (status === 429) return { code: code ?? 'rate_limited', message: MESSAGES.over_request_rate_limit }
  if (/token has expired|is invalid/i.test(msg)) return { code: 'otp_expired', message: MESSAGES.otp_expired }
  if (/email not confirmed/i.test(msg)) return { code: 'email_not_confirmed', message: MESSAGES.email_not_confirmed }
  if (/signups not allowed for otp/i.test(msg)) return { code: 'otp_disabled', message: MESSAGES.otp_disabled }
  return { code, message: msg || translate('lib.authErrors.somethingWentWrongPleaseTry') }
}

export function authErrorMessage(e: unknown): string {
  return authError(e).message
}
