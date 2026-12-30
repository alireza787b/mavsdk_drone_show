import { createContext } from 'react';

// Only running project defaults belong in a new review. An open review owns
// its choices even when the station reconnects with a different preset.
export const FlightTimingContext = createContext(null);
export const timingLabel = {
  coordinated: 'Strict',
  independent: 'Independent',
  best_effort: 'Best effort',
};
