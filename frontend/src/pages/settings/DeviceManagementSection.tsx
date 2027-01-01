import CollapsibleSection from '../../components/CollapsibleSection';
import ClientLimitsBlock from './deviceManagement/ClientLimitsBlock';
import ClientProfilesBlock from './deviceManagement/ClientProfilesBlock';
import ClientServerBlock from './deviceManagement/ClientServerBlock';

function DeviceManagementSection() {
  return (
    <CollapsibleSection
      title="Device Management"
      anchorId="device-management"
      subtitle="Profiles, devices, and the addresses apps use to reach this server."
    >
      <div className="space-y-6 divide-y divide-border [&>*:not(:first-child)]:pt-6">
        <ClientProfilesBlock />
        <ClientServerBlock />
        <ClientLimitsBlock />
      </div>
    </CollapsibleSection>
  );
}

export default DeviceManagementSection;
