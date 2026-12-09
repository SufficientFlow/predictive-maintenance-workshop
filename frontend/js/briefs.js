// Short "what's new" guide shown before levels 2 and 3 (on the waiting and results screens).

import { el } from './dashboard.js';

const BRIEFS = {
  2: {
    title: 'Up next, level 2: check the context',
    points: [
      'Four machines, plus an activity log on the right.',
      '◇ Engineers and ○ the system explain some odd readings: a test, a planned RPM change, a faulty sensor, a warmer hall. Those are not faults.',
      'Keep watching though: if a graph climbs far more than the log explains, it is still a fault.',
      'The model can\'t read the log. This is where you can beat it.',
    ],
  },
  3: {
    title: 'Up next, level 3: act on it',
    points: [
      'You have 2 engineers. "Send engineer" checks and fixes a machine in 20 seconds. A visit to a healthy machine costs 40 points.',
      'Both busy? "Turn off machine" stops a fault getting worse until an engineer is free. It costs 1 point per second.',
      'A breakdown costs 150 points. Engineer reports in the log say what they fixed, so watch for the same pattern again.',
      'Flags are only scored at the end, so you get no feedback on them during the level.',
    ],
  },
};

/** Fill `box` with the guide for `level`, or hide it if that level has none. */
export function renderBrief(box, level) {
  const brief = BRIEFS[level];
  box.hidden = !brief;
  if (!brief) return false;
  const list = el('ul');
  list.append(...brief.points.map((p) => el('li', null, p)));
  box.replaceChildren(el('h3', null, brief.title), list);
  return true;
}
