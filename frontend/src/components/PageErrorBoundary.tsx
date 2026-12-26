import { Component, type ReactNode } from 'react'
import { ErrorState } from './LoadingState'

type Props = { path: string; title?: string; children: ReactNode }
type State = { path: string; error?: Error }

/** Keeps the navigation, or the other blocks of a page, usable when a part fails to load or render. Another path tries again. */
export class PageErrorBoundary extends Component<Props, State> {
  state: State = { path: this.props.path }
  // A `key` would do the same but remount healthy pages, which stops a running chat.
  static getDerivedStateFromProps({ path }: Props, state: State) {
    return path === state.path ? null : { path, error: undefined }
  }
  static getDerivedStateFromError(error: unknown) {
    return { error: error instanceof Error ? error : new Error(String(error)) }
  }
  render() {
    const { error } = this.state
    if (!error) return this.props.children
    // After an update, an open tab can ask for a file that no longer exists. A reload fetches the current one.
    return <ErrorState critical title={this.props.title ?? 'This page could not be shown'} message="Reload to try again. If you have just updated Research, a reload loads the new version."
      details={error.message} retry={() => window.location.reload()} />
  }
}
