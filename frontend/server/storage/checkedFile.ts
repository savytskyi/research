import { createHash } from 'node:crypto'
import { readFile } from 'node:fs/promises'

/** Read published bytes and verify their manifest digest before decoding. The caller validates the path. */
export async function readCheckedFile(path: string, sha256: string, errorMessage: string, signal?: AbortSignal) {
  const content = await readFile(path, { signal })
  if (createHash('sha256').update(content).digest('hex') !== sha256) throw new Error(errorMessage)
  return content
}
