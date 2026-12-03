import { Env } from '../src/Bootstrap/Env'
import { runHomeServer } from './run'

const env = new Env()
env.load()

void runHomeServer({
  dataDirectoryPath: `${__dirname}/../data`,
  environment: env.getAll(),
}).catch((error: Error) => {
  console.error(`Could not start Home Server: ${error.message}`)
  process.exit(1)
})
