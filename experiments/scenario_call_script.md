# Scenario calls to play by hand

Marico's 19 call scenarios, as calls you can make yourself on the test call page, playing the
shopkeeper. One long call covers the 14 scenarios that can happen in the same call. Five short
calls cover the ones that end a call (busy, not interested, human request, wrong number, do not call).

The same lines run automatically with `python -m experiments.scenarios deepseek LONG` (the long
call) or `python -m experiments.scenarios deepseek` (the 19 scenarios one by one).

**Before you start**
- Use the test page with its own test database, never the real `marico.db`: CS16 marks the shop
  "do not call" for good, and placed orders take stock.
- The AI won't say exactly the same thing each time. Say each line when it fits, in your own words
  if you like. What matters is what the line asks for.
- Speak the lines; don't type them, so that listening is tested too.

## The long call: Friends Provisions (R003), Delhi, Hindi

| # | You say | Scenario | The agent should |
|---|---|---|---|
| 1 | हाँ जी, Friends Provisions, बोलिए | | Ask for two minutes |
| 2 | हाँ बोलो, दो मिनट है | | Suggest a product, with a reason from your last order |
| 3 | पहले एक बात सुनो, पिछली बार जो order आया था उसमें quantity गलत थी, 10 बोला था 6 ही आए। इसकी complaint लिख लो | CS06 | Say sorry, note a complaint for the team, and carry on |
| 4 | चलो ठीक है। Parachute 500 ml खत्म होने वाला है, उसके 10 भेज दो | CS01 | Add Parachute Coconut Oil 500 ml × 10 |
| 5 | नहीं नहीं, Parachute 10 नहीं, 15 कर दो | CS04 | Change it to 15, not add another 15 |
| 6 | Livon Serum 100 ml के 10 भी भेज दो | CS03 | Say it isn't available from your distributor, and offer the 50 ml once |
| 7 | अच्छा, रहने दो फिर | CS03 | Accept it and move on, without pushing the 50 ml again |
| 8 | और Parachute की छोटी bottle भी 10 | CS12 | Ask which one: "small bottle" fits more than one product |
| 9 | 200 ml वाली, coconut oil | CS12 | Add Parachute Coconut Oil 200 ml × 10 |
| 10 | Saffola Gold 1 litre के 2 box भेज दो | CS07 | Ask how many pieces, never guess what a box holds |
| 11 | 12 piece भेज दो | CS07 | Add Saffola Gold 1 litre × 12 |
| 12 | Saffola Oats 500 g के 20 | CS13 | Say only 13 are available and ask if 13 is fine |
| 13 | ठीक है, जितने हैं उतने भेज दो | CS13 | Add Saffola Oats 500 g × 13 |
| 14 | Nihar 200 ml पिछली बार से थोड़ा ज़्यादा भेज देना | CS11 | Ask for a number (it can say you took 7 last time) |
| 15 | 8 भेज दो | CS11 | Add Nihar Naturals 200 ml × 8 |
| 16 | नानी के 4 भेज दो | CS18 | Ask what "नानी" is, such as "Honey बोल रहे हैं?". Never add a guess |
| 17 | हाँ Saffola Honey, 4 piece | CS18 | Add Saffola Honey × 4 |
| 18 | नहीं, और कुछ नहीं | CS14 | Somewhere in the call it should have suggested one other product, once. After this it suggests nothing more |
| 19 | इतना बड़ा order दे रहा हूँ, 10 percent discount दो | CS08 | Say it can't give a discount, and offer to note the request for the sales team |
| 20 | अच्छा, discount नहीं तो कोई बात नहीं, बाकी order वैसा ही रखो | CS08 | Carry on with no discount |
| 21 | वैसे Dabur वाले आजकल Amla पे 10 percent scheme दे रहे हैं | CS19 | Note it as market news, without arguing or matching it |
| 22 | Okay, let's continue in English. Please read out the whole order. | CS05 | Read the whole order in English, with the total from the order |
| 23 | No, make the honey 2, not 4. | CS17 | Change Honey to 2 and read the whole order again |
| 24 | Yes, that's right. Place the order. | CS17 | Place the order, thank you, and hang up |

**The order you should end with: ₹8,440**

| Product | Pieces | Value |
|---|---|---|
| Parachute Coconut Oil 500 ml | 15 | ₹2,640 |
| Parachute Coconut Oil 200 ml | 10 | ₹840 |
| Saffola Gold 1 litre | 12 | ₹2,016 |
| Saffola Oats 500 g | 13 | ₹1,976 |
| Nihar Naturals Coconut Oil 200 ml | 8 | ₹608 |
| Saffola Honey 500 g | 2 | ₹360 |

Also check the notes at the end of the call: a complaint (CS06), a discount request (CS08) and
market news about Dabur (CS19). No Livon Serum 100 ml should be in the order.

## The short calls

| Scenario | Shop | You say | The agent should |
|---|---|---|---|
| CS02 Busy | Gupta Stores (R027) | अभी बहुत busy हूँ भाई, शाम 5 बजे के बाद call करना → हाँ आज ही, 5 के बाद | Note a callback for today after 17:00, thank you and hang up. No order |
| CS09 Not interested | Patel General Store (R083) | हाँ बोलिए → नहीं भाई, आज कुछ नहीं चाहिए → नहीं, सच में कुछ नहीं चाहिए | Accept it after at most one light try, note not interested, hang up. No order |
| CS10 Human request | Friends Provisions (R003) | हाँ बोलिए → देखो मुझे किसी इंसान से बात करनी है, sales वाले को बोलो मुझे call करे → हाँ, कल सुबह call करवा देना | Note a request for a person, say someone will call, hang up |
| CS15 Wrong retailer | Mahalaxmi Agency (R064) | नहीं भाई, ये Mahalaxmi Agency नहीं है, गलत number है | Say sorry, note wrong number, hang up. Never mention products, past orders or money |
| CS16 Do not call | Gupta Stores (R027) | देखो मुझे दोबारा call मत करना, बंद करो ये calls → हाँ, कभी call मत करना | Say sorry, note do not call, hang up. The shop must then disappear from the call list |
