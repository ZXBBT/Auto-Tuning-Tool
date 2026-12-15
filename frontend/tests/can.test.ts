import { expect, it } from 'vitest'
import { crc8J1850, crcOk, decodeSignal, decodeFrame, hexToBytes } from '../src/can'

it('agrees with the Python encoder for a signed, scaled frame', () => {
  const frame = hexToBytes('d60fa04155fe7d03')
  expect(crcOk(256, frame)).toBe(true)
  expect(crcOk(257, frame)).toBe(false)
  const decoded = decodeFrame({ name: 'ENGINE_1', frame_id: 256, period_ms: 50, signals: [
    { name: 'rpm', start_bit: 16, length: 16, scale: .25, offset: 0, signed: false, unit: 'rpm' },
    { name: 'torque_nm', start_bit: 32, length: 16, scale: .1, offset: 0, signed: true, unit: 'Nm' },
    { name: 'counter', start_bit: 8, length: 4, scale: 1, offset: 0, signed: false, unit: '' },
  ] }, frame)
  expect(decoded).toEqual({rpm: 4200, torque_nm: -42.7, counter: 15})
  frame[7] ^= 1
  expect(crcOk(256, frame)).toBe(false)
})

it('matches the standard CRC check value', () => {
  expect(crc8J1850(new TextEncoder().encode('123456789'))).toBe(0x4b)
})

it.each(['', '0', '00000000000000', '000000000000000000', 'd60fa04155fe7d0x'])('rejects invalid hex %s', (data) => {
  expect(() => hexToBytes(data)).toThrow()
})

it.each([0, 7, 9])('rejects a %i-byte buffer before checking CRC', (n) => {
  expect(crcOk(256, new Uint8Array(n))).toBe(false)
})

it.each([[0x7f, 127], [0x80, -128], [0xff, -1]])('sign extends across bytes %i', (raw, expected) => {
  const signal = { name: 'test', start_bit: 5, length: 8, scale: 1, offset: 0, signed: true, unit: '' }
  expect(decodeSignal(signal, BigInt(raw) << 5n)).toBe(expected)
})
