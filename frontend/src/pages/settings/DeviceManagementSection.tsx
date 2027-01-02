import type { ReactNode } from 'react';
import CollapsibleSection, { useCollapsibleOpen, useSectionVisible } from '../../components/CollapsibleSection';
import ClientLimitsBlock from './deviceManagement/ClientLimitsBlock';
import ClientProfilesBlock from './deviceManagement/ClientProfilesBlock';
import ClientRetentionBlock from './deviceManagement/ClientRetentionBlock';
import ClientServerBlock from './deviceManagement/ClientServerBlock';

// Each section fetches only while it is open or matches a search.
function DeviceSection({ title, subtitle, anchorId, render }: {
  title: string;
  subtitle: string;
  anchorId: string;
  render: (enabled: boolean) => ReactNode;
}) {
  const storageKey = `settings-section-${anchorId}`;
  const [open, setOpen] = useCollapsibleOpen(storageKey);
  const enabled = useSectionVisible(storageKey, open);
  return (
    <CollapsibleSection title={title} subtitle={subtitle} anchorId={anchorId} storageKey={storageKey} onToggle={setOpen}>
      {render(enabled)}
    </CollapsibleSection>
  );
}

function DeviceManagementSection() {
  return (
    <>
      <DeviceSection
        title="Profiles"
        anchorId="device-profiles"
        subtitle="Listeners, their devices, and how many requests each has used."
        render={(enabled) => <ClientProfilesBlock enabled={enabled} />}
      />
      <DeviceSection
        title="Server"
        anchorId="device-server"
        subtitle="The name and addresses apps use to reach this server."
        render={(enabled) => <ClientServerBlock enabled={enabled} />}
      />
      <DeviceSection
        title="Limits"
        anchorId="device-limits"
        subtitle="Caps on profiles, devices, stored data, and requests."
        render={(enabled) => <ClientLimitsBlock enabled={enabled} />}
      />
      <DeviceSection
        title="Episodes in use"
        anchorId="device-episodes-in-use"
        subtitle="Episodes that listeners still need, kept out of cleanup."
        render={(enabled) => <ClientRetentionBlock enabled={enabled} />}
      />
    </>
  );
}

export default DeviceManagementSection;
