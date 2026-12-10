import { Storage } from "happy-dom"
import { vi } from "vitest"

// Node 26 的全局 Web Storage 会遮蔽 happy-dom；显式使用已有 DOM 环境的存储实现。
vi.stubGlobal("localStorage", new Storage())
