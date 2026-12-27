const test = require('node:test')
const assert = require('node:assert/strict')
const { createSrcLoader } = require('./helpers/ts-runtime.cjs')

const loader = createSrcLoader()
const askCard = loader.load('components/outline/askCard.ts')
const outlineApi = loader.load('api/outline.ts')

const encoder = new TextEncoder()
const frame = (event, data) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`
const responseStream = (text) =>
  new Response(
    new ReadableStream({
      start(controller) {
        controller.enqueue(encoder.encode(text))
        controller.close()
      },
    }),
    { status: 200, headers: { 'Content-Type': 'text/event-stream' } },
  )

test('askCard 状态纯函数支持单选互斥、多选组合、自定义输入、单题跳过与全部跳过', () => {
  const ask = {
    ask_id: 'ask_demo',
    questions: [
      {
        id: 'q1',
        question: '故事基调？',
        options: ['温馨悬疑', '冷峻推理'],
        multi_select: false,
        recommended: '温馨悬疑',
      },
      {
        id: 'q2',
        question: '核心元素？',
        options: ['钟表机关', '海港日常', '蒸汽电车'],
        multi_select: true,
        recommended: null,
      },
      {
        id: 'q3',
        question: '预期篇幅？',
        options: ['8-12页', '16-24页'],
        multi_select: false,
        recommended: '16-24页',
      },
    ],
  }

  const drafts = askCard.createAskDrafts(ask)
  assert.equal(drafts.length, 3)

  drafts[0] = askCard.toggleAskOption(drafts[0], '温馨悬疑', false)
  assert.deepEqual(drafts[0].selectedOptions, ['温馨悬疑'])
  assert.equal(askCard.findNextUnansweredIndex(ask.questions, drafts, 0), 1)

  drafts[1] = askCard.toggleAskOption(drafts[1], '钟表机关', true)
  drafts[1] = askCard.toggleAskOption(drafts[1], '海港日常', true)
  drafts[1] = askCard.applyAskCustomText(drafts[1], '带一点奇幻色彩', true)
  assert.deepEqual(drafts[1].selectedOptions, ['钟表机关', '海港日常'])
  assert.equal(drafts[1].customText, '带一点奇幻色彩')

  drafts[2] = askCard.markAskDraftSkipped()
  assert.equal(askCard.isAskDraftAnswered(drafts[2]), false)

  const zhSub = askCard.buildAskCardSubmission(ask, drafts, { locale: 'zh' })
  assert.equal(zhSub.payload.ask_id, 'ask_demo')
  assert.equal(zhSub.payload.skipped_all, false)
  assert.equal(zhSub.payload.answers[2].skipped, true)
  assert.match(zhSub.displayMessage, /1\. 故事基调？ -> 温馨悬疑/)
  assert.match(zhSub.displayMessage, /2\. 核心元素？ -> 钟表机关 \/ 海港日常 \/ 带一点奇幻色彩/)
  assert.match(zhSub.displayMessage, /3\. 预期篇幅？ -> 已跳过/)

  const skippedSub = askCard.buildAskCardSubmission(ask, drafts, { skippedAll: true, locale: 'en' })
  assert.equal(skippedSub.payload.skipped_all, true)
  assert.ok(skippedSub.payload.answers.every((item) => item.skipped))
  assert.match(skippedSub.displayMessage, /Skipped these questions/)
})

test('streamOutlineChat 发送 ask_answers 并消费 ask_user 与 done.ask_user SSE 事件', async () => {
  const originalFetch = global.fetch
  const capturedBodies = []
  const receivedAsks = []
  const donePayloads = []

  const card = {
    ask_id: 'ask_sse_1',
    questions: [
      {
        id: 'q1',
        question: '主角性格倾向？',
        options: ['沉稳克制', '热血直率'],
        multi_select: false,
        recommended: '沉稳克制',
      },
    ],
  }

  global.fetch = async (_url, init) => {
    capturedBodies.push(JSON.parse(String(init?.body ?? '{}')))
    return responseStream(
      frame('token', { text: '请在下方卡片选择。' }) +
        frame('ask_user', { ask: card }) +
        frame('done', { thread_id: 'thread-ask', outline: null, ask_user: card }),
    )
  }

  try {
    await outlineApi.streamOutlineChat({
      threadId: 'thread-ask',
      message: '提交回答',
      askAnswers: {
        ask_id: 'ask_prev',
        skipped_all: false,
        answers: [
          {
            question_id: 'q1',
            question: '篇幅',
            selected_options: ['16页'],
            custom_text: '',
            skipped: false,
          },
        ],
      },
      onToken: () => {},
      onAskUser: (ask) => receivedAsks.push(ask),
      onDone: (tid, outline, askUser) => donePayloads.push({ tid, outline, askUser }),
      onError: (err) => {
        throw err
      },
    })

    assert.equal(capturedBodies.length, 1)
    assert.equal(capturedBodies[0].ask_answers.ask_id, 'ask_prev')
    assert.deepEqual(receivedAsks, [card])
    assert.deepEqual(donePayloads[0].askUser, card)
  } finally {
    global.fetch = originalFetch
  }
})
