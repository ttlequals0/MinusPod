import type { ComponentType } from 'react';
import CollapsibleSection, { useCollapsibleOpen, useSectionVisible } from '../../components/CollapsibleSection';
import ClientLimitsBlock from './deviceManagement/ClientLimitsBlock';
import ClientProfilesBlock from './deviceManagement/ClientProfilesBlock';
import ClientRetentionBlock from './deviceManagement/ClientRetentionBlock';
import ClientServerBlock from './deviceManagement/ClientServerBlock';

// One section per block; each fetches only while it is open or matches a search.
function DeviceSection({ title, subtitle, anchorId, Block }: {
  title: string;
  subtitle: string;
  anchorId: string;
  Block: ComponentType<{ enabled: boolean }>;
}) {
  const storageKey = `settings-section-${anchorId}`;
  const [open, setOpen] = useCollapsibleOpen(storageKey);
  const enabled = useSectionVisible(storageKey, open);
  return (
    <CollapsibleSection title={title} subtitle={subtitle} anchorId={anchorId} storageKey={storageKey} onToggle={setOpen}>
      <Block enabled={enabled} />
    </CollapsibleSection>
  );
}

function DeviceManagementSection() {
  return (
    <>
      <DeviceSection title="Profiles" anchorId="device-profiles" subtitle="Listeners and their devices" Block={ClientProfilesBlock} />
      <DeviceSection title="Server" anchorId="device-server" subtitle="Server name and addresses" Block={ClientServerBlock} />
      <DeviceSection
        title="Limits"
        anchorId="device-limits"
        subtitle="Caps on profiles, devices, stored data, and requests"
        Block={ClientLimitsBlock}
      />
      <DeviceSection title="Episodes in use" anchorId="device-episodes-in-use" subtitle="Which episodes cleanup retains" Block={ClientRetentionBlock} />
    </>
  );
}

export default DeviceManagementSection;
