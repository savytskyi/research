import { createContext, useContext } from 'react'

/** True inside an embedded route (components/EmbeddedRoute.tsx). */
export const EmbeddedContext = createContext(false)

export function useEmbedded() {
  return useContext(EmbeddedContext)
}
