const MAX_LENGTH = 500
const SECRET_NAME = /(KEY|TOKEN|SECRET|PASSWORD|PASSPHRASE|CREDENTIAL)/i
const SECRET_PARAMETER = /((?:^|[?&;\s"'])(?:[\w-]*(?:key|token|secret|password|passphrase|signature)|authorization)["']?\s*[=:]\s*["']?)(?:Bearer\s+)?[^\s&"']+/gi

/** One log line for an unexpected error, without configured credentials or credential-like parameters. */
export function errorSummary(error: unknown, env: NodeJS.ProcessEnv = process.env) {
  if (!(error instanceof Error)) return typeof error
  let message = error.message
  for (const [name, value] of Object.entries(env)) {
    if (value && value.length >= 4 && SECRET_NAME.test(name)) message = message.replaceAll(value, '[redacted]')
  }
  message = message.replace(SECRET_PARAMETER, '$1[redacted]').replace(/\s+/g, ' ').trim()
  return `${error.name}: ${message.slice(0, MAX_LENGTH)}`
}
