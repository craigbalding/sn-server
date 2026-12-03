import { InMemoryValetTokenRepository } from './InMemoryValetTokenRepository'

describe('InMemoryValetTokenRepository', () => {
  afterEach(() => {
    jest.useRealTimers()
  })

  it('remembers used tokens until their retention period expires', async () => {
    jest.useFakeTimers()
    const repository = new InMemoryValetTokenRepository()
    expect(await repository.isUsed('token')).toBe(false)

    await repository.markAsUsed('token')
    jest.advanceTimersByTime(24 * 60 * 60 * 1000 - 1)
    expect(await repository.isUsed('token')).toBe(true)
    expect(await repository.isUsed('other-token')).toBe(false)

    jest.advanceTimersByTime(1)
    expect(await repository.isUsed('token')).toBe(false)
  })
})
