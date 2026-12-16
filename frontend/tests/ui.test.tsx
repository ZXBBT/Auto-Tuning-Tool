// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { api, followJob, type JobSnapshot } from '../src/api'
import Optimizer from '../src/pages/Optimizer'
import LogAnalysis from '../src/pages/LogAnalysis'
import { downloadCsv } from '../src/download'

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

it('locks inputs immediately and prevents duplicate optimizer jobs', async () => {
  const submit = vi.spyOn(api, 'optimize').mockImplementation(() => new Promise(() => {}))
  render(<Optimizer meta={null} />)
  const button = screen.getByRole('button', {name: 'Run optimizer'})
  fireEvent.click(button)
  fireEvent.click(button)
  expect(submit).toHaveBeenCalledOnce()
  expect(screen.getAllByRole('slider').every(s => s.hasAttribute('disabled'))).toBe(true)
})

it('restores controls after queue rejection', async () => {
  vi.spyOn(api, 'optimize').mockRejectedValue(new Error('queue full'))
  render(<Optimizer meta={null} />)
  fireEvent.click(screen.getByRole('button', {name: 'Run optimizer'}))
  expect((await screen.findByRole('alert')).textContent).toBe('queue full')
  expect(screen.getByRole('button', {name: 'Run optimizer'}).hasAttribute('disabled')).toBe(false)
})

it('blocks oversized files locally', async () => {
  vi.spyOn(api, 'samples').mockResolvedValue([])
  const upload = vi.spyOn(api, 'analyzeUpload')
  const {container} = render(<LogAnalysis />)
  const file = new File([new Uint8Array(5 * 1024 ** 2 + 1)], 'large.csv')
  fireEvent.change(container.querySelector('input[type=file]')!, {target: {files: [file]}})
  expect((await screen.findByRole('alert')).textContent).toContain('5 MB')
  expect(upload).not.toHaveBeenCalled()
})

it('preserves a user selection if the sample list arrives late', async () => {
  let resolveSamples!: (s: Awaited<ReturnType<typeof api.samples>>) => void
  vi.spyOn(api, 'samples').mockReturnValue(new Promise(resolve => { resolveSamples = resolve }))
  vi.spyOn(api, 'analyzeUpload').mockImplementation(() => new Promise(() => {}))
  const sample = vi.spyOn(api, 'sampleAnalysis')
  const {container} = render(<LogAnalysis />)
  fireEvent.change(container.querySelector('input[type=file]')!, {target: {files: [new File(['x'], 'mine.csv')]}})
  await act(async () => resolveSamples([{id: 'sample', title: 'Demo', detail: ''}]))
  expect(screen.getByText('mine.csv')).toBeTruthy()
  expect(sample).not.toHaveBeenCalled()
})

class Stream extends EventTarget {
  static CLOSED = 2
  readyState = 0
  close = vi.fn(() => { this.readyState = Stream.CLOSED })
}

function follow() {
  const stream = new Stream()
  vi.stubGlobal('EventSource', class extends Stream { constructor() { super(); return stream } })
  const progress = vi.fn(), done = vi.fn(), error = vi.fn()
  const stop = followJob('id', progress, done, error)
  return {stream, progress, done, error, stop}
}

it('accepts an immediate terminal event without progress', () => {
  const {stream, done} = follow()
  stream.dispatchEvent(new MessageEvent('done', {data: '{"status":"done"}'}))
  expect(done).toHaveBeenCalledWith({status: 'done'})
  expect(stream.close).toHaveBeenCalled()
})

it('surfaces an SSE task error', () => {
  const {stream, error} = follow()
  stream.dispatchEvent(new MessageEvent('error', {data: '{"error":"infeasible"}'}))
  expect(error).toHaveBeenCalledWith('infeasible')
})

it.each(['running','queued','done','error'] as const)('checks the job after a lost stream (%s)', async status => {
  vi.spyOn(api, 'job').mockResolvedValue({status, error:'failed'} as JobSnapshot)
  const {stream, done, progress, error} = follow()
  stream.dispatchEvent(new Event('error'))
  await waitFor(() => expect(status === 'done' ? done : status === 'error' ? error : progress).toHaveBeenCalledOnce())
  expect(stream.close.mock.calls.length).toBe(['done', 'error'].includes(status) ? 1 : 0)
})

it('ignores a pending status check after unsubscribe', async () => {
  vi.spyOn(api, 'job').mockResolvedValue({status:'done'} as JobSnapshot)
  const {stream, stop, done} = follow()
  stream.dispatchEvent(new Event('error'))
  stop()
  await Promise.resolve()
  expect(done).not.toHaveBeenCalled()
})

it('quotes CSV special characters and revokes its object URL', async () => {
  let text = ''
  vi.stubGlobal('Blob', class { constructor(parts: string[]) { text = parts.join('') } })
  const revokeObjectURL = vi.fn()
  vi.stubGlobal('URL', {createObjectURL: () => 'blob:csv', revokeObjectURL})
  const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
  downloadCsv('test.csv', [])
  expect(click).not.toHaveBeenCalled()
  downloadCsv('test.csv', [{title:'a,"b"', value:'a\rb'}])
  expect(text).toBe('title,value\n"a,""b""","a\rb"')
  expect(revokeObjectURL).toHaveBeenCalledWith('blob:csv')
})


it('delivers completion only once across a status check and late SSE events', async () => {
  vi.spyOn(api, 'job').mockResolvedValue({status: 'done'} as JobSnapshot)
  const {stream, progress, done, error} = follow()
  stream.dispatchEvent(new Event('error'))
  await waitFor(() => expect(done).toHaveBeenCalledOnce())
  stream.dispatchEvent(new MessageEvent('done', {data: '{"status":"done"}'}))
  stream.dispatchEvent(new MessageEvent('progress', {data: '{"status":"running"}'}))
  expect(done).toHaveBeenCalledOnce()
  expect(progress).not.toHaveBeenCalled()
  expect(error).not.toHaveBeenCalled()
})

it('keeps newer SSE progress when an older status check fails', async () => {
  vi.spyOn(api, 'job').mockRejectedValue(new Error('offline'))
  const {stream, progress, error} = follow()
  stream.dispatchEvent(new Event('error'))
  stream.dispatchEvent(new MessageEvent('progress', {data: '{"status":"running"}'}))
  await Promise.resolve()
  expect(progress).toHaveBeenCalledOnce()
  expect(error).not.toHaveBeenCalled()
  expect(stream.close).not.toHaveBeenCalled()
})

it('unlocks the job when a closed stream cannot reconnect', async () => {
  vi.spyOn(api, 'job').mockResolvedValue({status: 'running'} as JobSnapshot)
  const {stream, error} = follow()
  stream.readyState = Stream.CLOSED
  stream.dispatchEvent(new Event('error'))
  await waitFor(() => expect(error).toHaveBeenCalledWith('connection to the server was lost'))
})
