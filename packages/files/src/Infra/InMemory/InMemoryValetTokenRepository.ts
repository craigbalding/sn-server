import { ValetTokenRepositoryInterface } from '../../Domain/ValetToken/ValetTokenRepositoryInterface'

export class InMemoryValetTokenRepository implements ValetTokenRepositoryInterface {
  private readonly usedTokens = new Set<string>()

  async markAsUsed(valetToken: string): Promise<void> {
    if (this.usedTokens.has(valetToken)) {
      return
    }

    this.usedTokens.add(valetToken)
    // Match the Redis repository's retention without keeping the process alive.
    setTimeout(() => this.usedTokens.delete(valetToken), 24 * 60 * 60 * 1000).unref()
  }

  async isUsed(valetToken: string): Promise<boolean> {
    return this.usedTokens.has(valetToken)
  }
}
