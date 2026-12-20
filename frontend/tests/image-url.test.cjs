const assert = require('node:assert/strict')
const test = require('node:test')

const { createSrcLoader } = require('./helpers/ts-runtime.cjs')

const { thumbnailUrl } = createSrcLoader().load('utils/imageUrl.ts')

test('thumbnailUrl appends whitelisted width for managed object URLs and preserves others', () => {
  assert.equal(thumbnailUrl('/api/objects/42/content', 160), '/api/objects/42/content?w=160')
  assert.equal(thumbnailUrl('/api/objects/42/content', 480), '/api/objects/42/content?w=480')
  assert.equal(thumbnailUrl('/api/objects/42/content', 960), '/api/objects/42/content?w=960')
  assert.equal(thumbnailUrl('/api/objects/42/content?w=480', 160), '/api/objects/42/content?w=160')
  assert.equal(thumbnailUrl('  /api/objects/7/content  ', 480), '/api/objects/7/content?w=480')

  // 非受管地址、外链、data URI 与空值原样安全返回
  assert.equal(thumbnailUrl('/a.png', 480), '/a.png')
  assert.equal(thumbnailUrl('https://cdn.example.invalid/a.png', 480), 'https://cdn.example.invalid/a.png')
  assert.equal(thumbnailUrl('data:image/png;base64,AAA', 160), 'data:image/png;base64,AAA')
  assert.equal(thumbnailUrl('/api/objects/0/content', 480), '/api/objects/0/content')
  assert.equal(thumbnailUrl('', 480), '')
  assert.equal(thumbnailUrl(null, 480), '')
  assert.equal(thumbnailUrl(undefined, 480), '')
})
