import { useState, type FormEvent } from 'react';
import { useQuery } from '@tanstack/react-query';
import { getSystemStatus } from '../../api/settings';
import { isBaseUrlSource, type SetupState } from '../../api/setup';
import { btnBase, btnPrimary } from '../../components/buttonStyles';
import { DemoDisabled } from '../../components/DemoDisabled';
import { FeedAddressInput } from '../../components/FeedAddress';
import { subHeading } from '../../components/pageStyles';
import { useFeedAddress } from '../../hooks/useFeedAddress';
import { useUnsavedChanges } from '../../hooks/useUnsavedChanges';

function FeedAddressForm({ baseUrl }: { baseUrl: SetupState['baseUrl'] }) {
  const address = useFeedAddress({ baseUrl });
  useUnsavedChanges(address.dirty);

  const [saved, setSaved] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!address.dirty || address.saving) return;
    setSaved(await address.save());
  };

  return (
    <form onSubmit={submit} noValidate className="space-y-3">
      <div>
        <h3 className={`${subHeading} mb-1`}>Feed address</h3>
        <p className="text-sm text-muted-foreground">
          Podcast apps use this address to reach MinusPod. It is written into every feed and into OPML exports.
        </p>
      </div>
      <FeedAddressInput
        id="feedAddress"
        value={address.value}
        onChange={address.setValue}
        error={address.error}
        disabled={address.saving}
        source={address.source}
      />
      {address.source !== 'env' && (
        <div className="flex flex-wrap items-center gap-3">
          <DemoDisabled>
            <button type="submit" disabled={!address.dirty || !address.value.trim() || address.saving} className={`${btnBase} ${btnPrimary}`}>
              {address.saving ? 'Saving...' : 'Save feed address'}
            </button>
          </DemoDisabled>
          {saved && !address.dirty && <span role="status" className="text-sm text-success">Feed address saved.</span>}
        </div>
      )}
    </form>
  );
}

function FeedAddressSettings() {
  const { data: status } = useQuery({ queryKey: ['status'], queryFn: () => getSystemStatus() });
  const settings = status?.settings;
  // Omit the row when the status call failed or has no address.
  if (typeof settings?.baseUrl !== 'string') return null;
  const source = isBaseUrlSource(settings.baseUrlSource) ? settings.baseUrlSource : 'default';
  return <FeedAddressForm baseUrl={{ value: settings.baseUrl, source }} />;
}

export default FeedAddressSettings;
