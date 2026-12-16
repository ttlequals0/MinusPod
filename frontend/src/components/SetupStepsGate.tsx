import { lazy, Suspense, type ReactNode } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useAuth } from '../context/AuthContext';
import { SETUP_STATE_QUERY_KEY, getSetupState } from '../api/setup';
import { SkeletonPageHeader, SkeletonRows } from './Skeleton';

const SetupSteps = lazy(() => import('../pages/SetupSteps'));

function Fallback() {
  return (
    <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-6">
      <SkeletonPageHeader />
      <SkeletonRows count={4} />
    </div>
  );
}

// Shows the setup steps after sign-in until setup is complete; a failed or malformed state answer lets the app render.
function SetupStepsGate({ children }: { children: ReactNode }) {
  const { isAuthenticated, setupComplete } = useAuth();
  // Only an explicit false from the auth status costs the extra request.
  const needsSteps = isAuthenticated && setupComplete === false && !__DEMO__;
  const { data, isPending } = useQuery({
    queryKey: SETUP_STATE_QUERY_KEY,
    queryFn: getSetupState,
    enabled: needsSteps,
    retry: false,
  });
  if (needsSteps && isPending) return <Fallback />;
  if (needsSteps && data && !data.complete) {
    return <Suspense fallback={<Fallback />}><SetupSteps state={data} /></Suspense>;
  }
  return <>{children}</>;
}

export default SetupStepsGate;
