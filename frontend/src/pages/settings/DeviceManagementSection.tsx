import CollapsibleSection, { useCollapsibleOpen, useSectionVisible } from '../../components/CollapsibleSection';
import ClientLimitsBlock from './deviceManagement/ClientLimitsBlock';
import ClientProfilesBlock from './deviceManagement/ClientProfilesBlock';
import ClientRetentionBlock from './deviceManagement/ClientRetentionBlock';
import ClientServerBlock from './deviceManagement/ClientServerBlock';

const STORAGE_KEY = 'settings-section-device-management';

function DeviceManagementSection() {
  // Fetch only while the card is on screen; the card is collapsed by default.
  const [open, setOpen] = useCollapsibleOpen(STORAGE_KEY);
  const enabled = useSectionVisible(STORAGE_KEY, open);
  return (
    <CollapsibleSection
      title="Device Management"
      anchorId="device-management"
      storageKey={STORAGE_KEY}
      onToggle={setOpen}
      subtitle="Profiles, devices, and the addresses apps use to reach this server."
    >
      <div className="space-y-6 divide-y divide-border [&>*:not(:first-child)]:pt-6 [&>*:not(:last-child)]:pb-6">
        <ClientProfilesBlock enabled={enabled} />
        <ClientServerBlock enabled={enabled} />
        <ClientLimitsBlock enabled={enabled} />
        <ClientRetentionBlock enabled={enabled} />
      </div>
    </CollapsibleSection>
  );
}

export default DeviceManagementSection;
