import { setTimeout as delay } from 'node:timers/promises'

/** Waits for a state that no event announces, such as a file written by a child process. There is no deadline here:
 *  the runner's --test-timeout (package.json) ends a test that hangs. */
export async function until<T>(read: () => T | Promise<T>, ready: (value: T) => boolean = Boolean): Promise<T> {
  while (true) {
    const value = await read()
    if (ready(value)) return value
    await delay(10)
  }
}
