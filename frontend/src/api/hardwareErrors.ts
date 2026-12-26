/** How many of `/api/hardware/errors` are the hardware's: entries of config.yaml that do not work are listed there too. */
export const countHardware = (errors?: { type?: string }[]): number =>
  errors?.filter((error) => error.type !== 'config').length ?? 0;
