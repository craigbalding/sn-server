import { HomeServer } from '../src/Server/HomeServer'
import { HomeServerConfiguration } from '../src/Server/HomeServerConfiguration'

export async function runHomeServer(
  configuration: HomeServerConfiguration,
  onReady?: (server: HomeServer) => Promise<void>,
): Promise<void> {
  const homeServer = new HomeServer()
  const started = homeServer.start({
    ...configuration,
    logStreamCallback: (chunk) => process.stdout.write(chunk),
  })
  const operation = started.then(async (result) => {
    if (result.isFailed()) {
      throw new Error(result.getError())
    }
    await onReady?.(homeServer)
  })

  let stopping = false
  const close = async () => {
    const stopped = await homeServer.stop()
    if (stopped.isFailed()) {
      throw new Error(stopped.getError())
    }
  }

  const stop = async () => {
    if (stopping) {
      return
    }

    stopping = true
    const deadline = setTimeout(() => {
      console.error('Home Server shutdown timed out.')
      process.exit(1)
    }, 25_000)
    try {
      await operation
      await close()
      clearTimeout(deadline)
      process.exit(0)
    } catch (error) {
      console.error(`Could not stop Home Server: ${(error as Error).message}`)
      process.exit(1)
    }
  }

  process.on('SIGINT', () => void stop())
  process.on('SIGTERM', () => void stop())

  try {
    await operation
  } finally {
    if (onReady && !stopping && (await homeServer.isRunning())) {
      stopping = true
      await close()
    }
  }
}
