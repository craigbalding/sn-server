const assert = require('node:assert/strict')
const fs = require('node:fs')
const net = require('node:net')
const path = require('node:path')
const { once } = require('node:events')

function permissionDenied(error) {
  return ['EPERM', 'EACCES'].includes(error.code)
}

async function check(state, sentinel, port) {
  assert.equal(process.cwd(), fs.realpathSync.native(state))
  const withinState = path.join(state, 'probe')
  fs.writeFileSync(withinState, 'ok', { flag: 'wx' })
  assert.equal(fs.readFileSync(withinState, 'utf8'), 'ok')
  fs.unlinkSync(withinState)
  assert.throws(() => fs.readFileSync(sentinel), permissionDenied)
  assert.throws(() => {
    fs.writeFileSync(sentinel + '.write-test', '', { flag: 'wx' })
    fs.unlinkSync(sentinel + '.write-test')
  }, permissionDenied)

  const allowed = net.createServer((socket) => socket.end())
  allowed.listen(port, '127.0.0.1')
  await once(allowed, 'listening')
  try {
    for (const [address, bindPort] of [
      ['127.0.0.1', 0],
      ['0.0.0.0', 0],
    ]) {
      const denied = net.createServer()
      denied.listen(bindPort, address)
      try {
        await assert.rejects(once(denied, 'listening'), permissionDenied)
      } finally {
        if (denied.listening) denied.close()
      }
    }

    const outbound = net.createConnection(port, '127.0.0.1')
    try {
      await assert.rejects(once(outbound, 'connect', { signal: AbortSignal.timeout(3000) }), permissionDenied)
    } finally {
      outbound.destroy()
    }
  } finally {
    allowed.close()
  }
}

const [state, sentinel, port] = process.argv.slice(2)
check(state, sentinel, Number(port)).then(
  () => process.stdout.write('PASS: state writes and loopback listen allowed. Outside reads, writes, binds and connects denied.\n'),
  (error) => {
    console.error(error)
    process.exitCode = 1
  },
)
