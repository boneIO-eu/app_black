/**
 * How many of `/api/hardware/errors` are parts that do not work. Listed there
 * too are entries of config.yaml, and the supply and the temperature, which
 * ControllerAlarmBanner says on every page.
 */
export const countHardware = (errors?: { type?: string }[]): number =>
  errors?.filter((error) => !['config', 'power', 'temperature'].includes(error.type ?? '')).length ?? 0;
