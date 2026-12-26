import { ErrorState } from '../../components/LoadingState'

export function CryptoError({ message }: { message: string }) {
  return <ErrorState message={message} hint={null} />
}
