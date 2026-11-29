/**
 * Polyfills for the very new JavaScript APIs pdf.js 6 calls (Map/WeakMap `getOrInsert` and
 * `getOrInsertComputed`, the "upsert" proposal). Browsers that lack them (Chromium before 145,
 * Safari, Firefox ESR) otherwise fail to render pages ("getOrInsertComputed is not a function").
 * Imported first by the main-thread pdf.js loader and by the pdf.js worker wrapper.
 */
type Upsert<K, V> = {
  getOrInsert?: (key: K, value: V) => V
  getOrInsertComputed?: (key: K, make: (key: K) => V) => V
}

function install(proto: { has(k: unknown): boolean; get(k: unknown): unknown; set(k: unknown, v: unknown): unknown } & Upsert<unknown, unknown>) {
  if (typeof proto.getOrInsert !== 'function') {
    Object.defineProperty(proto, 'getOrInsert', {
      configurable: true,
      writable: true,
      value(this: typeof proto, key: unknown, value: unknown) {
        if (this.has(key)) return this.get(key)
        this.set(key, value)
        return value
      },
    })
  }
  if (typeof proto.getOrInsertComputed !== 'function') {
    Object.defineProperty(proto, 'getOrInsertComputed', {
      configurable: true,
      writable: true,
      value(this: typeof proto, key: unknown, make: (key: unknown) => unknown) {
        if (this.has(key)) return this.get(key)
        const value = make(key)
        this.set(key, value)
        return value
      },
    })
  }
}

install(Map.prototype as never)
install(WeakMap.prototype as never)

export {}
