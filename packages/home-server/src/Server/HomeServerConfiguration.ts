export interface HomeServerConfiguration {
  dataDirectoryPath: string
  promotionPending?: () => boolean
  environment?: { [name: string]: string }
  logStreamCallback?: (chunk: Buffer) => void
}
