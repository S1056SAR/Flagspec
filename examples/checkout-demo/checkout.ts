import flagsmith from "@flagsmith/flagsmith";

export async function renderCheckoutButton(userId: string, anonId: string) {
  // Bug (FS003): uses hasFeature instead of getExperimentFlag on an active experiment flag
  const enabled = flagsmith.hasFeature("checkout_cta_copy");
  // Bug (FS002): trackEvent uses a different identifier than exposure
  const expFlag = flagsmith.getExperimentFlag("checkout_cta_copy", userId);
  flagsmith.trackEvent("Checkout_Completed", { identifier: anonId });
  return { enabled, variant: expFlag.value };
}