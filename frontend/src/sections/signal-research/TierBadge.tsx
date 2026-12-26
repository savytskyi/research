import {
  TIER_HELP, TIER_SHORT,
  TIER_TONE
} from '../../lib/signalResearch'
import type { EvidenceBadge } from '../../lib/signalResearch'
import { Chip } from '../../components/Chip'


export function TierBadge({ tier }: { tier: EvidenceBadge }) {
  return <Chip tone={TIER_TONE[tier]} label={TIER_SHORT[tier]} title={TIER_HELP[tier]} />
}
