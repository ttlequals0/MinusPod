import { useState } from 'react';
import { focusRing } from './fieldStyles';
import { Badge } from './Badge';

interface Props {
  communityId: string;
  version?: number;
  protected?: boolean;
}

export function CommunityBadge({ communityId, version, protected: isProtected }: Props) {
  const [expanded, setExpanded] = useState(false);
  const label = `AdSieve${version ? ` v${version}` : ''}`;
  const full = `${label} - ${communityId}${isProtected ? ' - protected' : ''}`;
  return (
    <Badge
      tone="teal"
      title={full}
      wrap={expanded}
      className={`hover:bg-c-teal/30 transition-colors ${focusRing}`}
      onClick={(e) => {
        e.stopPropagation();
        setExpanded((v) => !v);
      }}
    >
      {expanded ? full : label}
    </Badge>
  );
}
