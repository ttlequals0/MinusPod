import { Link } from 'react-router';
import { focusRing } from './fieldStyles';

function YouTubeOffNotice({ id, className }: { id: string; className: string }) {
  return (
    <p id={id} className={className}>
      YouTube feeds are turned off. Enable them in{' '}
      <Link to="/settings#youtube" className={`text-primary underline underline-offset-2 ${focusRing}`}>Settings</Link>.
    </p>
  );
}

export default YouTubeOffNotice;
