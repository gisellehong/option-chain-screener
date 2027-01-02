declare const __PRIVATE_SITE__: boolean;

/** True on the local development server and the private build; the public build drops everything behind it. */
export const privateSite: boolean = __PRIVATE_SITE__;
