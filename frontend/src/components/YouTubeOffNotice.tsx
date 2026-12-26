import { Link } from 'react-router';
import { focusRing } from './fieldStyles';

function YouTubeOffNotice({ id, className, role }: { id: string; className: string; role?: 'alert' | 'status' | 'note' }) {
  return (
    <p id={id} role={role} className={className}>
      YouTube feeds are turned off. Enable them in{' '}
      <Link to="/settings#youtube" className={`text-primary underline underline-offset-2 ${focusRing}`}>Settings</Link>.
    </p>
  );
}

export default YouTubeOffNotice;
