const assert = require('node:assert/strict')
const test = require('node:test')
const { createSrcLoader } = require('./helpers/ts-runtime.cjs')

const loader = createSrcLoader({})
const errorsMod = loader.load('api/errors.ts')
const sseMod = loader.load('api/sse.ts')
const outlineApi = loader.load('api/outline.ts')
const referencesApi = loader.load('api/references.ts')

const frame = (event, payload) => `event: ${event}\r\ndata: ${JSON.stringify(payload)}\r\n\r\n`
const responseStream = (text, status = 200) => {
  const bytes = new TextEncoder().encode(text)
  return new Response(
    new ReadableStream({
      start(controller) {
        // 故意按 7 字节切断 CRLF 和中文 UTF-8 字符，验证流边界不丢失文字或帧。
        for (let index = 0; index < bytes.length; index += 7) {
          controller.enqueue(bytes.slice(index, index + 7))
        }
        controller.close()
      },
    }),
    { status, headers: { 'Content-Type': 'text/event-stream' } },
  )
}

test('streamSse 兼容 CRLF 分片、多字节 UTF-8、跳过心跳注释帧并支持 AbortSignal', async () => {
  const original = global.fetch
  const calls = []
  const frames = []
  const text =
    ': ping\r\n\r\n' +
    ': keep-alive\r\n' +
    frame('token', { text: '你好，世界' }) +
    'event: multi\r\ndata: line1\r\ndata: line2\r\n\r\n'
  const controller = new AbortController()
  global.fetch = async (...args) => {
    calls.push(args)
    return responseStream(text)
  }
  try {
    await sseMod.streamSse({
      url: '/api/outline/chat/stream',
      body: { thread_id: 't-1', message: '你好' },
      signal: controller.signal,
      onEvent: (parsed) => frames.push(parsed),
    })
    assert.equal(calls.length, 1)
    assert.equal(calls[0][0], '/api/outline/chat/stream')
    assert.equal(calls[0][1].method, 'POST')
    assert.equal(calls[0][1].signal, controller.signal)
    assert.equal(calls[0][1].headers.Accept, 'text/event-stream')
    assert.equal(frames.length, 2)
    assert.equal(frames[0].event, 'token')
    assert.deepEqual(sseMod.parseSseJsonData(frames[0]), { text: '你好，世界' })
    assert.equal(frames[1].event, 'multi')
    assert.equal(frames[1].data, 'line1\nline2')
  } finally {
    global.fetch = original
  }
})

test('streamSse 在 \\r 与 \\n 跨分片边界、1 字节分片、纯 CR 与无尾空行 EOF 下均不丢事件名', async () => {
  const original = global.fetch
  const streamChunks = (chunks) =>
    new Response(
      new ReadableStream({
        start(controller) {
          for (const item of chunks) {
            controller.enqueue(typeof item === 'string' ? new TextEncoder().encode(item) : item)
          }
          controller.close()
        },
      }),
      { status: 200, headers: { 'Content-Type': 'text/event-stream' } },
    )

  try {
    // 1) 精确在 event 行的 \r 与 \n 之间切块 + 在 \r\n\r 与 \n 之间切块
    const splitFrames = []
    global.fetch = async () =>
      streamChunks([
        'event: token\r',
        '\ndata: {"text":"第一"}\r\n\r',
        '\nevent: snapshot_job\r',
        '\ndata: {"job":{"id":7}}\r\n\r\n',
      ])
    await sseMod.streamSse({
      url: '/api/outline/chat/stream',
      body: {},
      onEvent: (parsed) => splitFrames.push(parsed),
    })
    assert.deepEqual(
      splitFrames.map((f) => [f.event, JSON.parse(f.data)]),
      [
        ['token', { text: '第一' }],
        ['snapshot_job', { job: { id: 7 } }],
      ],
    )

    // 2) 1 字节逐字节分片 + 纯 CR 换行 + 无尾空行 EOF
    const byteFrames = []
    const payloadText =
      ': ping\r\n\r\n' +
      'event: token\r\ndata: {"text":"中文分片"}\r\n\r\n' +
      'event: done\rdata: {"thread_id":"t-cr"}\r\r' +
      'event: tail\ndata: {"ok":true}'
    const allBytes = new TextEncoder().encode(payloadText)
    global.fetch = async () =>
      streamChunks(Array.from(allBytes, (byte) => new Uint8Array([byte])))
    await sseMod.streamSse({
      url: '/api/outline/chat/stream',
      body: {},
      onEvent: (parsed) => byteFrames.push(parsed),
    })
    assert.deepEqual(
      byteFrames.map((f) => [f.event, JSON.parse(f.data)]),
      [
        ['token', { text: '中文分片' }],
        ['done', { thread_id: 't-cr' }],
        ['tail', { ok: true }],
      ],
    )
  } finally {
    global.fetch = original
  }
})

test('streamSse 在 HTTP 错误与非法 JSON 载荷下抛出带状态码的 ApiError', async () => {
  const original = global.fetch
  try {
    global.fetch = async () =>
      new Response(JSON.stringify({ detail: { code: 'job.already_active', message: 'Active job exists' } }), {
        status: 409,
        headers: { 'Content-Type': 'application/json' },
      })
    await assert.rejects(
      sseMod.streamSse({ url: '/api/outline/chat/stream', body: {}, onEvent: () => {} }),
      (error) => error instanceof errorsMod.ApiError && error.status === 409 && error.code === 'job.already_active',
    )

    assert.throws(
      () => sseMod.parseSseJsonData({ event: 'token', id: null, data: '{bad-json' }),
      (error) => error instanceof errorsMod.ApiError,
    )
  } finally {
    global.fetch = original
  }
})

test('streamOutlineChat 通过统一 api/sse.ts 消费 token、snapshot_job、done 与 error', async () => {
  const original = global.fetch
  const tokens = []
  const snapshotJobs = []
  const doneEvents = []
  const errors = []
  const mockJob = {
    id: 701,
    kind: 'outline_snapshot',
    lane: 'llm',
    project_id: 1,
    target_type: 'conversation_session',
    target_id: 3,
    status: 'queued',
    cancel_requested: false,
    error_code: null,
    error_params: {},
    attempt: 0,
    started_at: null,
    finished_at: null,
    created_at: '2026-12-12T00:00:00Z',
    updated_at: '2026-12-12T00:00:00Z',
  }
  const streamText =
    ': ping\r\n\r\n' +
    frame('token', { text: '第1段' }) +
    frame('token', { text: '第2段' }) +
    frame('snapshot_job', { job: mockJob }) +
    frame('done', { thread_id: 'thread-1', snapshot_job: mockJob })

  global.fetch = async () => responseStream(streamText)
  try {
    await outlineApi.streamOutlineChat({
      threadId: 'thread-1',
      message: '更新大纲',
      onToken: (text) => tokens.push(text),
      onSnapshotJob: (job) => snapshotJobs.push(job),
      onDone: (tid, job) => doneEvents.push({ tid, job }),
      onError: (err) => errors.push(err),
    })
    assert.deepEqual(tokens, ['第1段', '第2段'])
    assert.equal(snapshotJobs.length, 1)
    assert.equal(snapshotJobs[0].id, 701)
    assert.equal(doneEvents.length, 1)
    assert.equal(doneEvents[0].tid, 'thread-1')
    assert.equal(doneEvents[0].job.id, 701)
    assert.equal(errors.length, 0)

    global.fetch = async () =>
      responseStream(frame('error', { code: 'outline.session_invalid', message: 'Invalid session' }))
    await outlineApi.streamOutlineChat({
      threadId: 'thread-1',
      message: 'hi',
      onToken: () => {},
      onDone: () => {},
      onError: (err) => errors.push(err),
    })
    assert.equal(errors.length, 1)
    assert.equal(errors[0].code, 'outline.session_invalid')
  } finally {
    global.fetch = original
  }
})

test('submitReferencePromptBatch 一次 POST 返回 202 { job }，并在冲突或参数错误时抛出 ApiError', async () => {
  const original = global.fetch
  const calls = []
  const items = [
    { entity_type: 'character', entity_id: 1, roles: ['identity_face'], tool_preset_id: 1 },
    { entity_type: 'prop', reference_subject_id: 2, roles: ['prop_reference'], tool_preset_id: 1 },
  ]
  const jobPayload = {
    id: 801,
    kind: 'reference_prompt_batch',
    lane: 'llm',
    project_id: 9,
    target_type: 'comic_project',
    target_id: 9,
    status: 'queued',
    cancel_requested: false,
    error_code: null,
    error_params: {},
    attempt: 0,
    started_at: null,
    finished_at: null,
    created_at: '2026-12-12T00:00:00Z',
    updated_at: '2026-12-12T00:00:00Z',
  }
  global.fetch = async (...args) => {
    calls.push(args)
    return new Response(JSON.stringify({ job: jobPayload }), {
      status: 202,
      headers: { 'Content-Type': 'application/json' },
    })
  }
  try {
    const result = await referencesApi.submitReferencePromptBatch(9, items)
    assert.equal(calls.length, 1)
    assert.equal(calls[0][0], '/api/references/projects/9/prompt-preview/batch')
    assert.deepEqual(JSON.parse(calls[0][1].body).items, items)
    assert.equal(result.job.id, 801)
    assert.equal(result.job.kind, 'reference_prompt_batch')

    global.fetch = async () =>
      new Response(JSON.stringify({ detail: { code: 'job.already_active', message: 'Conflict' } }), {
        status: 409,
        headers: { 'Content-Type': 'application/json' },
      })
    await assert.rejects(
      referencesApi.submitReferencePromptBatch(9, items),
      (error) => error instanceof errorsMod.ApiError && error.status === 409 && error.code === 'job.already_active',
    )
  } finally {
    global.fetch = original
  }
})
