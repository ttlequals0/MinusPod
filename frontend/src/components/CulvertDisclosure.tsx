import { focusRing } from './fieldStyles';
import { CULVERT_ACCEPTABLE_USE_URL, CULVERT_PRIVACY_URL } from '../utils/culvertLinks';

const link = `text-primary underline hover:no-underline ${focusRing}`;

interface Props {
  // Authenticated feeds are off and turning Culvert on switches them on.
  feedAuthWillTurnOn?: boolean;
  // Name the OPML export as the way to re-add feeds whose local URL gains a key.
  mentionOpml?: boolean;
}

// What a person agrees to before Culvert is turned on; shared by the Settings prompt and first-run setup.
function CulvertDisclosure({ feedAuthWillTurnOn = false, mentionOpml = true }: Props) {
  return (
    <div className="space-y-3">
      <ul className="list-disc space-y-1.5 pl-5">
        <li>Your feed address becomes public through the Culvert relay.</li>
        <li>The relay operator can see traffic as it passes through.</li>
        <li>This server must stay on. While it is off, remote feeds do not load.</li>
        {feedAuthWillTurnOn && (
          <li>
            Authenticated feeds will be turned on. Local feed URLs gain a key and change once.
            {mentionOpml && ' Export an OPML file from Data management afterwards to re-add them in your apps.'}
          </li>
        )}
      </ul>
      <p className="text-muted-foreground">
        Read the{' '}
        <a href={CULVERT_ACCEPTABLE_USE_URL} target="_blank" rel="noopener noreferrer" className={link}>acceptable use policy</a>
        {' '}and the{' '}
        <a href={CULVERT_PRIVACY_URL} target="_blank" rel="noopener noreferrer" className={link}>privacy statement</a>
        {' '}first.
      </p>
    </div>
  );
}

export default CulvertDisclosure;
