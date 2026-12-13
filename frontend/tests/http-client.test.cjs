const { test } = require('node:test')
const assert = require('node:assert/strict')
const { createSrcLoader } = require('./helpers/ts-runtime.cjs')

const loader = createSrcLoader()
const { ApiError } = loader.load('api/errors.ts')
const { buildRequestUrl, request } = loader.load('api/http.ts')

const withFetchAndStorage = async (fn, locale = 'zh') => {
  const originalFetch = global.fetch
  const originalStorage = global.localStorage
  global.localStorage = {
    getItem: (key) => (key === 'comaic-locale' ? locale : null),
    setItem() {},
    removeItem() {},
  }
  try {
    return await fn()
  } finally {
    global.fetch = originalFetch
    global.localStorage = originalStorage
  }
}

test('buildRequestUrl appends defined query params and ignores null/undefined', () => {
  assert.equal(buildRequestUrl('/api/jobs'), '/api/jobs')
  assert.equal(
    buildRequestUrl('/api/jobs', { project_id: 3, active: true, kind: undefined, target_id: null }),
    '/api/jobs?project_id=3&active=true',
  )
  assert.equal(
    buildRequestUrl('/api/jobs?limit=5', { active: false }),
    '/api/jobs?limit=5&active=false',
  )
  assert.equal(buildRequestUrl('/api/jobs', { active: undefined, kind: null }), '/api/jobs')
})

test('request attaches locale and JSON headers and parses JSON payload', async () => {
  await withFetchAndStorage(async () => {
    const calls = []
    global.fetch = async (url, init) => {
      calls.push({ url, init })
      return new Response(JSON.stringify({ ok: true, id: 7 }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })
    }

    const result = await request('/api/projects', {
      method: 'POST',
      query: { include: 'all' },
      body: JSON.stringify({ title: 'Demo' }),
    })

    assert.deepEqual(result, { ok: true, id: 7 })
    assert.equal(calls.length, 1)
    assert.equal(calls[0].url, '/api/projects?include=all')
    const headers = calls[0].init.headers
    assert.equal(headers.get('Content-Type'), 'application/json')
    assert.equal(headers.get('X-Locale'), 'en')
    assert.equal(headers.get('Accept-Language'), 'en')
  }, 'en')
})

test('request returns undefined on 204 No Content and empty 200 responses', async () => {
  await withFetchAndStorage(async () => {
    let index = 0
    global.fetch = async () => {
      index += 1
      if (index === 1) return new Response(null, { status: 204 })
      if (index === 2) return new Response('', { status: 200, headers: { 'Content-Length': '0' } })
      return new Response('   ', { status: 200 })
    }

    assert.equal(await request('/api/projects/1', { method: 'DELETE' }), undefined)
    assert.equal(await request('/api/projects/2', { method: 'DELETE' }), undefined)
    assert.equal(await request('/api/projects/3', { method: 'DELETE' }), undefined)
  })
})

test('request omits JSON Content-Type for FormData uploads while preserving locale headers', async () => {
  await withFetchAndStorage(async () => {
    let capturedHeaders
    global.fetch = async (_url, init) => {
      capturedHeaders = init.headers
      return new Response(JSON.stringify({ id: 99 }), { status: 200 })
    }
    const form = new FormData()
    form.append('role', 'identity_face')
    const result = await request('/api/visual-settings/projects/1/assets/upload', {
      method: 'POST',
      body: form,
    })

    assert.deepEqual(result, { id: 99 })
    assert.equal(capturedHeaders.has('Content-Type'), false)
    assert.equal(capturedHeaders.get('X-Locale'), 'zh')
    assert.equal(capturedHeaders.get('Accept-Language'), 'zh')
  })
})

test('request parses structured backend error responses into ApiError with code and status', async () => {
  await withFetchAndStorage(async () => {
    global.fetch = async () =>
      new Response(
        JSON.stringify({
          detail: { code: 'job.already_active', message: '任务已在运行中' },
        }),
        { status: 409, headers: { 'Content-Type': 'application/json' } },
      )

    await assert.rejects(
      request('/api/references/projects/1/generation-tasks', { method: 'POST' }),
      (error) =>
        error instanceof ApiError &&
        error.status === 409 &&
        error.code === 'job.already_active' &&
        error.message === '任务已在运行中',
    )
  })
})

test('request forwards AbortSignal and propagates AbortError without wrapping', async () => {
  await withFetchAndStorage(async () => {
    const controller = new AbortController()
    let seenSignal
    global.fetch = async (_url, init) => {
      seenSignal = init.signal
      const abortError = new DOMException('Aborted', 'AbortError')
      throw abortError
    }
    controller.abort()

    await assert.rejects(
      request('/api/settings/script-review-rules/test', {
        method: 'POST',
        signal: controller.signal,
      }),
      (error) => error.name === 'AbortError' && !(error instanceof ApiError),
    )
    assert.equal(seenSignal, controller.signal)
  })
})

test('request falls back to zh locale when localStorage throws', async () => {
  const originalFetch = global.fetch
  const originalStorage = global.localStorage
  global.localStorage = {
    getItem() {
      throw new Error('storage disabled')
    },
  }
  let capturedHeaders
  global.fetch = async (_url, init) => {
    capturedHeaders = init.headers
    return new Response(JSON.stringify({ ok: true }), { status: 200 })
  }
  try {
    await request('/api/projects')
    assert.equal(capturedHeaders.get('X-Locale'), 'zh')
    assert.equal(capturedHeaders.get('Accept-Language'), 'zh')
  } finally {
    global.fetch = originalFetch
    global.localStorage = originalStorage
  }
})
