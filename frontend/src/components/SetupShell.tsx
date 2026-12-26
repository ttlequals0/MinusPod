import type { ReactNode } from 'react';
import { useTheme } from '../context/ThemeContext';
import { uiUrl } from '../urlPrefix';

interface SetupShellProps {
  title?: string;
  intro?: ReactNode;
  step?: { index: number; total: number };
  children: ReactNode;
}

// Centered card with the logo for sign-in, first run and the setup steps.
function SetupShell({ title, intro, step, children }: SetupShellProps) {
  const { theme } = useTheme();
  return (
    <div className="min-h-screen flex items-center justify-center bg-background safe-x pt-[max(1rem,env(safe-area-inset-top))] pb-[max(1rem,env(safe-area-inset-bottom))]">
      <div className="w-full max-w-sm">
        <div className="bg-card border border-border rounded-lg p-6 sm:p-8">
          <div className="text-center mb-8">
            <img
              src={uiUrl(theme === 'dark' ? '/logo-dark.svg' : '/logo.svg')}
              alt="MinusPod"
              width={520}
              height={160}
              className="h-10 w-auto mx-auto"
            />
            {step && (
              <div
                role="group"
                aria-label={`Step ${step.index} of ${step.total}`}
                className="mt-4 flex items-center justify-center gap-2"
              >
                <ol className="flex gap-1.5" aria-hidden="true">
                  {Array.from({ length: step.total }, (_, i) => (
                    <li key={i} className={`h-1 w-6 rounded-full ${i < step.index ? 'bg-primary' : 'bg-border'}`} />
                  ))}
                </ol>
                <span className="text-xs text-muted-foreground tabular-nums">Step {step.index} of {step.total}</span>
              </div>
            )}
            {title && <h1 className="text-lg font-semibold text-foreground mt-4">{title}</h1>}
            {intro && <p className="text-sm text-muted-foreground mt-2 [text-wrap:balance]">{intro}</p>}
          </div>
          {children}
        </div>
      </div>
    </div>
  );
}

export default SetupShell;
