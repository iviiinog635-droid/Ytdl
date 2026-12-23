import assert from 'node:assert/strict'
import { test } from 'node:test'
import { videoId } from '../src/youtube.js'

const ID = 'aBcDeFgH_-1'

for (const url of [
  ID,
  `https://www.youtube.com/watch?v=${ID}&list=PL123&t=10s`,
  `youtube.com/watch?v=${ID}`,
  `https://youtu.be/${ID}?si=x`,
  `https://m.youtube.com/shorts/${ID}`,
  `https://music.youtube.com/watch?v=${ID}`,
  `https://www.youtube.com/live/${ID}`,
]) test(`acepta ${url}`, () => assert.equal(videoId(url), ID))

for (const url of [
  '',
  'hola',
  `https://youtube.com.evil.test/watch?v=${ID}`,
  'https://www.youtube.com/playlist?list=PL123',
  'https://www.youtube.com/watch?v=corto',
]) test(`rechaza ${url || 'vacío'}`, () => assert.equal(videoId(url), null))
