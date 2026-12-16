import { expect } from "@playwright/test";
import { formatSourceTime } from "../../src/v2/analysis-format";
import {
  bannedHomeKeys,
  catalogs,
  gate,
  homeUrl,
  keyboardAndLayout,
  mockTotal,
  analysisTest as test,
  unavailable,
} from "./total-browser";
import { totalB, totalE, totalO, totalP, totalS } from "./total-fixtures";

for (const [document, label, path] of [
  [totalE, "Enable a source", "/app/sources"],
  [totalO, "Import a file", "/app/import"],
] as const) {
  test(`AC-ANL-012D-01 Home offers only ${label} without an amount`, async ({
    page,
  }) => {
    const { cryptoReads } = await mockTotal(page, { document });
    await page.goto(homeUrl);
    const main = page.getByRole("main");
    await expect(main.getByRole("heading", { level: 1 })).toHaveText("Home");
    await expect(
      main.getByText(
        catalogs["en-CA"][
          document === totalE ? "anl012d.noData" : "anl012d.noHoldings"
        ],
      ),
    ).toBeVisible();
    await expect(
      main.getByRole("link").or(main.getByRole("button")),
    ).toHaveCount(1);
    await expect(main.getByRole("link", { name: label })).toHaveAttribute(
      "href",
      path,
    );
    await expect(main).not.toContainText(/CA\$|0\.00|\$0/);
    expect(cryptoReads).toEqual([]);
  });
}

test("AC-ANL-012D-01 pending Home shows its structure but no zero", async ({
  page,
}) => {
  const hold = gate();
  await mockTotal(page, {
    document: totalE,
    beforeTotal: async () => {
      await hold.promise;
      return false;
    },
  });
  try {
    await page.goto(homeUrl);
    const main = page.getByRole("main");
    await expect(main.getByRole("heading", { level: 1 })).toHaveText("Home");
    await expect(main.locator('[aria-busy="true"]')).toHaveCount(2);
    await expect(main).not.toContainText("0");
  } finally {
    hold.resolve();
  }
  await expect(page.getByRole("main").getByRole("link")).toHaveText(
    "Enable a source",
  );
});

test("AC-ANL-012D-02 Home shows securities and cash without tracked crypto", async ({
  page,
}) => {
  const { cryptoReads } = await mockTotal(page, { document: totalS });
  await page.goto(homeUrl);
  const main = page.getByRole("main");
  for (const text of [
    "CA$3,500.00",
    "Securities",
    "CA$3,200.00",
    "Cash",
    "CA$300.00",
    "Crypto",
    "Not tracked yet",
  ]) {
    await expect(main.getByText(text, { exact: true })).toBeVisible();
  }
  expect(cryptoReads).toEqual([]);
});

test("AC-ANL-012D-03 Home displays Total amounts and only takes times from Crypto", async ({
  page,
}) => {
  const { cryptoReads } = await mockTotal(page);
  await page.goto(homeUrl);
  const main = page.getByRole("main");
  await expect(main.getByText("CA$4,750.00", { exact: true })).toBeVisible();
  await expect(main.getByText("CA$1,250.00", { exact: true })).toBeVisible();
  await expect(main).toContainText(
    `Holdings updated ${formatSourceTime("2026-11-30", "en-CA", "UTC")}`,
  );
  await expect(main).not.toContainText("9,999");
  await expect(main.locator("a, button")).toHaveCount(1);
  await expect(main.getByRole("button", { name: "Refresh" })).toBeVisible();
  await main.getByText("Includes estimates", { exact: true }).click();
  await expect(
    main.getByText(catalogs["en-CA"]["anl012b.reasonAcquisitionsHeld"]),
  ).toBeVisible();
  await expect.poll(() => cryptoReads).toEqual(["CAD"]);
});

for (const locale of ["en-CA", "zh-TW", "zh-CN"] as const) {
  for (const [name, document] of [
    ["B", totalB],
    ["P", totalP],
  ] as const) {
    test(`AC-ANL-012D-04 Home excludes V1 wording for ${name} in ${locale}`, async ({
      page,
    }) => {
      await mockTotal(page, { document });
      await page.goto(homeUrl);
      await page
        .getByRole("complementary")
        .getByRole("combobox")
        .selectOption(locale);
      await expect(page.locator("html")).toHaveAttribute("lang", locale);
      const main = page.getByRole("main");
      const catalog = catalogs[locale];
      await expect(main.getByRole("heading", { level: 1 })).toHaveText(
        catalog["wlP0011a.home"],
      );
      await expect(
        main.getByText(catalog["anl012d.trackedValue"]),
      ).toBeVisible();
      await main.locator("summary").click();
      for (const key of bannedHomeKeys)
        await expect(main).not.toContainText(catalog[key]);
      await expect(main).not.toContainText(/portfolio|edition/i);
    });
  }
}

test("AC-ANL-012D-05 Home shows a single partial marker with reasons on demand", async ({
  page,
}) => {
  await mockTotal(page, { document: totalP });
  await page.goto(homeUrl);
  const main = page.getByRole("main");
  await expect(main.getByText("CA$4,750.00", { exact: true })).toBeVisible();
  const partial = main.getByText("Partial", { exact: true });
  await expect(partial).toHaveCount(1);
  await expect(main.getByText("Includes estimates")).toHaveCount(0);
  await partial.click();
  await expect(
    main.getByText(catalogs["en-CA"]["anl012b.reasonValueUnavailable"]),
  ).toBeVisible();
});

test("AC-ANL-012D-05 Home keeps values during a failed refresh and retries both reads", async ({
  page,
}) => {
  const { cryptoReads } = await mockTotal(page, {
    beforeTotal: async (route, count) => count === 2 && unavailable(route),
  });
  await page.goto(homeUrl);
  const main = page.getByRole("main");
  await expect.poll(() => cryptoReads.length).toBe(1);
  await main.getByRole("button", { name: "Refresh" }).click();
  await expect(main.getByRole("alert")).toHaveText(
    catalogs["en-CA"]["anl012b.refreshFailed"],
  );
  await expect(main.getByText("CA$4,750.00", { exact: true })).toBeVisible();
  await main.getByRole("button", { name: "Retry" }).click();
  await expect(main.getByRole("alert")).toHaveCount(0);
  await expect.poll(() => cryptoReads).toEqual(["CAD", "CAD", "CAD"]);
});

test("AC-ANL-012D-05 P, then Refresh answers 503", async ({ page }) => {
  await mockTotal(page, {
    document: totalP,
    beforeTotal: async (route, count) => count === 2 && unavailable(route),
  });
  await page.goto(homeUrl);
  const main = page.getByRole("main");
  const partial = main.getByText("Partial", { exact: true });
  await expect(partial).toBeVisible();
  await main.getByRole("button", { name: "Refresh" }).click();
  await expect(main.getByRole("alert")).toHaveText(
    catalogs["en-CA"]["anl012b.refreshFailed"],
  );
  await expect(main.getByText("CA$4,750.00", { exact: true })).toBeVisible();
  await expect(partial).toHaveCount(1);
  await expect(partial).toBeVisible();
});

test("AC-ANL-012D-06 Home is keyboard accessible in both themes and widths", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1024, height: 768 });
  await mockTotal(page);
  await page.goto(homeUrl);
  const main = page.getByRole("main");
  await expect(main.getByText("CA$4,750.00", { exact: true })).toBeVisible();
  await keyboardAndLayout(page, [
    main.locator("summary"),
    main.getByRole("button", { name: "Refresh" }),
  ]);
});
