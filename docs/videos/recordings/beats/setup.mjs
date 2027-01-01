// First-time setup video, walked on a disposable instance with an empty data folder, opened directly on localhost so no setup token is asked.
// Needs a targets file for that instance (TARGETS=...) and no session; the wizard can be walked once per data folder, so reset the folder before every take.
import { pointerClick, pointerType, sleep } from '../helpers.mjs';
const PASSWORD = 'correct-horse-battery-staple';
export const SETTINGS = { anonymous: true, pointer: true, showInputs: true };
const mark = (name, t0) => console.log(`mark ${name} ${((Date.now() - t0) / 1000).toFixed(1)}`);
export const BEATS = {
  walk: { dev: 'phone', url: '/',
    run: async (p) => {
      const t0 = Date.now();
      await p.getByRole('heading', { name: 'Welcome to MinusPod' }).waitFor(); await p.mouse.move(195, 520); await sleep(2200);
      mark('password', t0);
      await pointerType(p, p.getByRole('textbox', { name: 'New password' }), PASSWORD);
      await pointerType(p, p.getByRole('textbox', { name: 'Confirm password' }), PASSWORD);
      await sleep(600); await pointerClick(p, p.getByRole('button', { name: 'Set password' }));
      await p.getByRole('heading', { name: /^(Feed access|Feed address)$/ }).waitFor(); await sleep(2800);
      mark('address', t0);
      await pointerClick(p, p.getByRole('button', { name: /^(Save and continue|Continue)$/ }));
      await p.getByRole('heading', { name: 'Save your encryption key' }).waitFor(); await sleep(2800);
      mark('key', t0);
      await pointerClick(p, p.getByRole('button', { name: 'Copy key' })); await sleep(900);
      await pointerClick(p, p.getByRole('checkbox', { name: 'I saved this key' })); await sleep(500);
      await pointerClick(p, p.getByRole('button', { name: 'Continue' }));
      await p.getByRole('heading', { name: 'Almost done' }).waitFor(); await sleep(2400);
      mark('finish', t0);
      await pointerClick(p, p.getByRole('button', { name: /^(Skip for now|Finish later)$/ }));
      const dialog = p.getByRole('dialog'); await dialog.waitFor({ state: 'visible', timeout: 15000 }); await sleep(2600);
      mark('adsieve', t0);
      const opt = dialog.getByRole('radio', { name: /Receive and contribute/ });
      await opt.evaluate((el) => el.scrollIntoView({ block: 'center' }));
      await pointerClick(p, opt); await sleep(900);
      await pointerClick(p, dialog.getByRole('button', { name: 'Save choice' }));
      await dialog.waitFor({ state: 'hidden', timeout: 15000 }); await sleep(3500);
      mark('app', t0);
    } },
};
