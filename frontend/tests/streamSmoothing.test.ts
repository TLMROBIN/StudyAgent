import assert from 'node:assert/strict'
import { StreamSmoother } from '../src/utils/streamSmoothing.ts'

function createManualClock() {
  const scheduled: Array<() => void> = []
  return {
    scheduled,
    schedule: (callback: () => void) => { scheduled.push(callback); return scheduled.length },
    cancel: (handle: unknown) => {
      const index = Number(handle) - 1
      if (index >= 0 && index < scheduled.length) scheduled[index] = () => {}
    },
    tick() {
      const callbacks = scheduled.splice(0)
      for (const callback of callbacks) callback()
    },
  }
}

{
  const clock = createManualClock()
  const parts: string[] = []
  const smoother = new StreamSmoother({ append: (text) => parts.push(text), schedule: clock.schedule, cancel: clock.cancel })
  smoother.push('第一句。第二句。')
  assert.equal(parts.length, 0, 'push must not append synchronously; text drains on ticks')
  clock.tick()
  assert.ok(parts[0].length > 0, 'a tick must drain part of the backlog')
  smoother.flush()
  assert.equal(parts.join(''), '第一句。第二句。', 'flush must release every remaining character, in order')
}

{
  const clock = createManualClock()
  const parts: string[] = []
  const smoother = new StreamSmoother({ append: (text) => parts.push(text), schedule: clock.schedule, cancel: clock.cancel })
  for (const text of ['先看定义域。', '再判断增减性。', '最后比较端点。']) smoother.push(text)
  while (clock.scheduled.length) clock.tick()
  assert.equal(parts.join(''), '先看定义域。再判断增减性。最后比较端点。', 'many bursts must end as the exact full text')
  assert.ok(parts.length >= 2, 'a large backlog must drain in several small steps instead of one jump')
}

{
  const clock = createManualClock()
  const parts: string[] = []
  const smoother = new StreamSmoother({ append: (text) => parts.push(text), schedule: clock.schedule, cancel: clock.cancel, maxCharsPerTick: 4 })
  const long = '一二三四五六七八九十一二三四五六七八九十一二三四五'
  smoother.push(long)
  clock.tick()
  assert.ok(parts.at(-1)!.length <= 4, 'maxCharsPerTick must cap each visible step')
  assert.equal(parts.reduce((total, part) => total + part.length, 0), 3)
  assert.equal(smoother.pendingChars, long.length - 3)
}

{
  const clock = createManualClock()
  const parts: string[] = []
  const smoother = new StreamSmoother({ append: (text) => parts.push(text), schedule: clock.schedule, cancel: clock.cancel })
  smoother.push('已到达但尚未显示的内容')
  smoother.reset()
  clock.tick()
  assert.deepEqual(parts, [], 'reset must drop undisplayed text without appending it')
  smoother.flush()
  assert.deepEqual(parts, [], 'a smoother after reset must stay empty')
}

{
  const clock = createManualClock()
  const parts: string[] = []
  const smoother = new StreamSmoother({ append: (text) => parts.push(text), schedule: clock.schedule, cancel: clock.cancel })
  smoother.push('第一段')
  clock.tick()
  assert.ok(parts.join('').length >= 1 && parts.join('').length < 3, 'a short backlog drains partially, keeping the typewriter cadence')
  smoother.dispose()
  const shownBeforeDispose = parts.join('')
  smoother.push('中止后到达的残留')
  clock.tick()
  assert.equal(parts.join(''), shownBeforeDispose, 'dispose must stop draining and ignore later pushes')
}

{
  // 模拟真实时序：慢首块（安全闸门积压）后紧跟两个常规句子块，done 覆盖最终文本
  const clock = createManualClock()
  const parts: string[] = []
  const smoother = new StreamSmoother({ append: (text) => parts.push(text), schedule: clock.schedule, cancel: clock.cancel })
  smoother.push('老师先反问：这道题的条件里哪个量是未知的目标量？')
  smoother.push('能否先把已知条件列成等式？')
  smoother.flush()
  assert.equal(parts.join(''), '老师先反问：这道题的条件里哪个量是未知的目标量？能否先把已知条件列成等式？', 'server text must reach the bubble byte-for-byte')
}

console.log('streamSmoothing tests passed')
