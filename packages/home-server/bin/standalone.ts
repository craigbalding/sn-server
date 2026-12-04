import { randomBytes } from 'crypto'
import {
  existsSync,
  linkSync,
  lstatSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  realpathSync,
  rmSync,
  writeFileSync,
} from 'fs'
import { isAbsolute, join, relative, resolve, sep } from 'path'
import type { HomeServer } from '../src/Server/HomeServer'
import { runHomeServer } from './run'

const secretNames = [
  'JWT_SECRET',
  'AUTH_JWT_SECRET',
  'ENCRYPTION_SERVER_KEY',
  'PSEUDO_KEY_PARAMS_KEY',
  'VALET_TOKEN_SECRET',
  'ADMIN_KEY',
]

function loadSecrets(stateDirectory: string): Record<string, string> {
  const path = join(stateDirectory, 'secrets.json')
  try {
    lstatSync(path)
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== 'ENOENT') {
      throw error
    }

    if (existsSync(join(stateDirectory, 'database', 'home_server.sqlite'))) {
      throw new Error('secrets.json is missing for an existing database. Restore the original secrets file.')
    }

    const temporaryDirectory = mkdtempSync(join(stateDirectory, '.secrets-'))
    try {
      const temporaryPath = join(temporaryDirectory, 'secrets.json')
      const secrets = Object.fromEntries(secretNames.map((name) => [name, randomBytes(32).toString('hex')]))
      writeFileSync(temporaryPath, JSON.stringify(secrets) + '\n', { mode: 0o600, flag: 'wx' })
      // Publish a complete file without replacing secrets written by another invocation.
      try {
        linkSync(temporaryPath, path)
      } catch (error) {
        if ((error as NodeJS.ErrnoException).code !== 'EEXIST') {
          throw error
        }
      }
    } finally {
      rmSync(temporaryDirectory, { recursive: true, force: true })
    }
  }

  const stat = lstatSync(path)
  if (!stat.isFile() || stat.uid !== process.getuid?.() || (stat.mode & 0o077) !== 0) {
    throw new Error('secrets.json must be a private regular file owned by the service user.')
  }

  let parsed: Record<string, unknown> | null
  try {
    parsed = JSON.parse(readFileSync(path, 'utf8'))
  } catch {
    throw new Error('secrets.json is unreadable or contains invalid JSON.')
  }

  const secrets: Record<string, string> = {}
  for (const name of secretNames) {
    const value = parsed?.[name]
    if (typeof value !== 'string' || !/^[0-9a-f]{64}$/.test(value)) {
      throw new Error(`secrets.json has an invalid ${name}. Restore the original secrets file.`)
    }
    secrets[name] = value
  }

  return secrets
}

function provisionFiles(args: string[]): (server: HomeServer) => Promise<void> {
  const [username, id, expiration, quota] = args
  const endsAt = new Date(expiration)
  const subscriptionId = Number(id)
  const uploadBytesLimit = Number(quota)
  if (
    (args.length !== 4 && args.length !== 5) ||
    !username ||
    !/^\d+$/.test(id) ||
    !Number.isSafeInteger(subscriptionId) ||
    subscriptionId < 1 ||
    !Number.isFinite(+endsAt) ||
    +endsAt <= Date.now() ||
    !/^\d+$/.test(quota) ||
    !Number.isSafeInteger(uploadBytesLimit) ||
    uploadBytesLimit < 1
  ) {
    throw new Error(
      'Usage: start.sh STATE HTTPS_ORIGIN --provision-files EMAIL SUBSCRIPTION_ID EXPIRATION QUOTA_BYTES [port]',
    )
  }

  return async (server) => {
    const result = await server.activatePremiumFeatures({
      username,
      subscriptionId,
      endsAt,
      uploadBytesLimit,
      cancelPreviousSubscription: true,
    })
    if (result.isFailed()) {
      throw new Error(result.getError())
    }
    process.stdout.write('File entitlement saved.\n')
  }
}

async function start(): Promise<void> {
  const [directory, publicUrl, mode = '3127', ...args] = process.argv.slice(2)
  const isProvisioning = mode === '--provision-files'
  if (!directory || !isAbsolute(directory) || !publicUrl || (!isProvisioning && args.length > 0)) {
    throw new Error('Usage: start.sh /absolute/state/directory https://hostname [port]')
  }
  const port = isProvisioning ? args[4] ?? '13128' : mode
  if (!/^\d+$/.test(port) || +port < 1 || +port > 65535) {
    throw new Error('Port must be an integer from 1 through 65535.')
  }

  const origin = new URL(publicUrl)
  if (
    origin.protocol !== 'https:' ||
    origin.username ||
    origin.password ||
    origin.pathname !== '/' ||
    origin.search ||
    origin.hash
  ) {
    throw new Error('The public URL must be an HTTPS origin without credentials, path, query or fragment.')
  }

  const onReady = isProvisioning ? provisionFiles(args) : undefined
  const repo = realpathSync(resolve(__dirname, '../../../..'))
  const requestedState = resolve(directory)
  // Check before creating anything and again after resolving symlinks.
  const insideSource = (path: string) => {
    const fromRepo = relative(repo, path)
    return fromRepo === '' || (fromRepo !== '..' && !fromRepo.startsWith(`..${sep}`) && !isAbsolute(fromRepo))
  }
  if (insideSource(requestedState)) {
    throw new Error('Store Home Server state outside the source checkout.')
  }

  process.umask(0o077)
  mkdirSync(requestedState, { recursive: true, mode: 0o700 })
  const stateDirectory = realpathSync(requestedState)
  if (insideSource(stateDirectory)) {
    throw new Error('Store Home Server state outside the source checkout.')
  }
  const stat = lstatSync(stateDirectory)
  if (stat.uid !== process.getuid?.() || (stat.mode & 0o077) !== 0) {
    throw new Error('The state directory must be private and owned by the service user. Use chmod 700.')
  }

  mkdirSync(join(stateDirectory, 'database'), { recursive: true, mode: 0o700 })
  mkdirSync(join(stateDirectory, 'uploads'), { recursive: true, mode: 0o700 })
  process.chdir(stateDirectory)
  const hold = join(stateDirectory, '.sn-promotion-pending')
  const promotionPending = () => lstatSync(hold, { throwIfNoEntry: false }) !== undefined

  await runHomeServer(
    {
      dataDirectoryPath: stateDirectory,
      promotionPending: promotionPending() ? promotionPending : undefined,
      environment: {
        ...loadSecrets(stateDirectory),
        NODE_ENV: 'production',
        LOG_LEVEL: 'info',
        BIND_ADDRESS: '127.0.0.1',
        PORT: port,
        DB_TYPE: 'sqlite',
        CACHE_TYPE: 'memory',
        FILES_SERVER_URL: origin.origin,
        COOKIE_DOMAIN: origin.hostname,
        COOKIE_SECURE: 'true',
        E2E_TESTING: 'false',
      },
    },
    onReady,
  )
}

void start().catch((error: Error) => {
  console.error(`Could not start Home Server: ${error.message}`)
  process.exit(1)
})
